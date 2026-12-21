use unsafe_libopus::{
    opus_decode, opus_decoder_create, opus_decoder_destroy, opus_encode, opus_encoder_create,
    opus_encoder_ctl, opus_encoder_destroy, OpusDecoder, OpusEncoder, OPUS_APPLICATION_VOIP,
    OPUS_SET_SIGNAL_REQUEST, OPUS_SET_VBR_REQUEST, OPUS_SIGNAL_MUSIC,
};

use super::Error;

pub const SAMPLE_RATE: i32 = 48_000;
pub const FRAME_SAMPLES: usize = 960;
const MAX_PACKET: usize = 1500;
const MAX_FRAME_SAMPLES: usize = 5760;

pub struct Encoder(*mut OpusEncoder);

unsafe impl Send for Encoder {}

impl Encoder {
    pub fn new() -> Result<Self, Error> {
        let mut err = 0;
        let st = unsafe { opus_encoder_create(SAMPLE_RATE, 1, OPUS_APPLICATION_VOIP, &mut err) };
        if st.is_null() || err != 0 {
            return Err(Error::Audio(format!("opus encoder init failed ({err})")));
        }
        unsafe {
            opus_encoder_ctl!(st, OPUS_SET_SIGNAL_REQUEST, OPUS_SIGNAL_MUSIC);
            opus_encoder_ctl!(st, OPUS_SET_VBR_REQUEST, 0);
        }
        Ok(Self(st))
    }

    pub fn encode(&mut self, frame: &[i16; FRAME_SAMPLES]) -> Result<Vec<u8>, Error> {
        let mut out = vec![0u8; MAX_PACKET];
        let n = unsafe {
            opus_encode(
                self.0,
                frame.as_ptr(),
                FRAME_SAMPLES as i32,
                out.as_mut_ptr(),
                MAX_PACKET as i32,
            )
        };
        if n < 0 {
            return Err(Error::Audio(format!("opus encode failed ({n})")));
        }
        out.truncate(n as usize);
        Ok(out)
    }
}

impl Drop for Encoder {
    fn drop(&mut self) {
        unsafe { opus_encoder_destroy(self.0) }
    }
}

pub struct Decoder(*mut OpusDecoder);

unsafe impl Send for Decoder {}

impl Decoder {
    pub fn new() -> Result<Self, Error> {
        let mut err = 0;
        let st = unsafe { opus_decoder_create(SAMPLE_RATE, 1, &mut err) };
        if st.is_null() || err != 0 {
            return Err(Error::Audio(format!("opus decoder init failed ({err})")));
        }
        Ok(Self(st))
    }

    pub fn decode(&mut self, packet: &[u8]) -> Result<Vec<i16>, Error> {
        let mut pcm = vec![0i16; MAX_FRAME_SAMPLES];
        let n = unsafe {
            opus_decode(
                self.0,
                packet.as_ptr(),
                packet.len() as i32,
                pcm.as_mut_ptr(),
                MAX_FRAME_SAMPLES as i32,
                0,
            )
        };
        if n < 0 {
            return Err(Error::Audio(format!("opus decode failed ({n})")));
        }
        pcm.truncate(n as usize);
        Ok(pcm)
    }
}

impl Drop for Decoder {
    fn drop(&mut self) {
        unsafe { opus_decoder_destroy(self.0) }
    }
}
