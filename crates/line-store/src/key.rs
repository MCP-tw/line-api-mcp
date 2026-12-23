use hkdf::Hkdf;
use sha2::Sha256;

use crate::{Error, Result};

const SALT: &[u8] = b"line-client/line.db";
const KEY_INFO: &[u8] = b"sqlcipher key v1";
const ANDROID_ID_INFO: &[u8] = b"android id v1";

pub fn derive_key(machine_id: &str) -> [u8; 32] {
    derive(machine_id, KEY_INFO)
}

pub fn derive_android_id(machine_id: &str) -> String {
    hex::encode(derive::<8>(machine_id, ANDROID_ID_INFO))
}

fn derive<const N: usize>(machine_id: &str, info: &[u8]) -> [u8; N] {
    let mut out = [0u8; N];
    Hkdf::<Sha256>::new(Some(SALT), machine_id.trim().as_bytes())
        .expand(info, &mut out)
        .expect("valid HKDF-SHA256 length");
    out
}

pub fn machine_key() -> Result<[u8; 32]> {
    Ok(derive_key(&machine_id()?))
}

pub fn machine_android_id() -> Result<String> {
    Ok(derive_android_id(&machine_id()?))
}

pub fn machine_id() -> Result<String> {
    let id = platform::machine_id()?;
    let id = id.trim();
    if id.is_empty() {
        return Err(Error::MachineId("empty".into()));
    }
    Ok(id.to_string())
}

#[cfg(target_os = "macos")]
mod platform {
    use std::ffi::{c_char, c_void, CStr};

    use crate::{Error, Result};

    type CFTypeRef = *const c_void;
    const UTF8: u32 = 0x0800_0100;

    #[link(name = "IOKit", kind = "framework")]
    extern "C" {
        fn IOServiceMatching(name: *const c_char) -> *mut c_void;
        fn IOServiceGetMatchingService(main_port: u32, matching: *mut c_void) -> u32;
        fn IORegistryEntryCreateCFProperty(
            entry: u32,
            key: CFTypeRef,
            alloc: CFTypeRef,
            options: u32,
        ) -> CFTypeRef;
        fn IOObjectRelease(object: u32) -> i32;
    }

    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFStringCreateWithCString(
            alloc: CFTypeRef,
            s: *const c_char,
            encoding: u32,
        ) -> CFTypeRef;
        fn CFStringGetCString(s: CFTypeRef, buf: *mut c_char, size: isize, encoding: u32) -> u8;
        fn CFGetTypeID(cf: CFTypeRef) -> usize;
        fn CFStringGetTypeID() -> usize;
        fn CFRelease(cf: CFTypeRef);
    }

    pub fn machine_id() -> Result<String> {
        unsafe {
            let service = IOServiceGetMatchingService(
                0,
                IOServiceMatching(c"IOPlatformExpertDevice".as_ptr()),
            );
            if service == 0 {
                return Err(Error::MachineId("IOPlatformExpertDevice not found".into()));
            }
            let key = CFStringCreateWithCString(std::ptr::null(), c"IOPlatformUUID".as_ptr(), UTF8);
            let value = IORegistryEntryCreateCFProperty(service, key, std::ptr::null(), 0);
            CFRelease(key);
            IOObjectRelease(service);
            if value.is_null() {
                return Err(Error::MachineId("IOPlatformUUID missing".into()));
            }
            let mut buf = [0 as c_char; 128];
            let ok = CFGetTypeID(value) == CFStringGetTypeID()
                && CFStringGetCString(value, buf.as_mut_ptr(), buf.len() as isize, UTF8) != 0;
            CFRelease(value);
            if !ok {
                return Err(Error::MachineId("IOPlatformUUID unreadable".into()));
            }
            Ok(CStr::from_ptr(buf.as_ptr()).to_string_lossy().into_owned())
        }
    }
}

#[cfg(windows)]
mod platform {
    use winreg::enums::{HKEY_LOCAL_MACHINE, KEY_READ, KEY_WOW64_64KEY};
    use winreg::RegKey;

    use crate::{Error, Result};

    pub fn machine_id() -> Result<String> {
        RegKey::predef(HKEY_LOCAL_MACHINE)
            .open_subkey_with_flags(
                r"SOFTWARE\Microsoft\Cryptography",
                KEY_READ | KEY_WOW64_64KEY,
            )
            .and_then(|k| k.get_value::<String, _>("MachineGuid"))
            .map_err(|e| Error::MachineId(format!("MachineGuid: {e}")))
    }
}

#[cfg(all(unix, not(target_os = "macos")))]
mod platform {
    use crate::{Error, Result};

    pub fn machine_id() -> Result<String> {
        ["/etc/machine-id", "/var/lib/dbus/machine-id"]
            .iter()
            .find_map(|p| {
                std::fs::read_to_string(p)
                    .ok()
                    .filter(|s| !s.trim().is_empty())
            })
            .ok_or_else(|| Error::MachineId("/etc/machine-id missing".into()))
    }
}
