#[cfg(target_os = "macos")]
pub fn open(url: &str) {
    use std::ffi::c_void;

    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFURLCreateWithBytes(
            alloc: *const c_void,
            bytes: *const u8,
            len: isize,
            encoding: u32,
            base: *const c_void,
        ) -> *const c_void;
        fn CFRelease(cf: *const c_void);
    }
    #[link(name = "CoreServices", kind = "framework")]
    extern "C" {
        fn LSOpenCFURLRef(url: *const c_void, launched: *mut *const c_void) -> i32;
    }
    const UTF8: u32 = 0x0800_0100;
    unsafe {
        let cf = CFURLCreateWithBytes(
            std::ptr::null(),
            url.as_ptr(),
            url.len() as isize,
            UTF8,
            std::ptr::null(),
        );
        if !cf.is_null() {
            LSOpenCFURLRef(cf, std::ptr::null_mut());
            CFRelease(cf);
        }
    }
}

#[cfg(windows)]
pub fn open(url: &str) {
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    let wide = |s: &str| s.encode_utf16().chain(Some(0)).collect::<Vec<u16>>();
    let (verb, target) = (wide("open"), wide(url));
    unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            verb.as_ptr(),
            target.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            SW_SHOWNORMAL,
        );
    }
}

#[cfg(not(any(target_os = "macos", windows)))]
pub fn open(_url: &str) {}
