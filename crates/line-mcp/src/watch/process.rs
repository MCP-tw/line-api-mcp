#[cfg(target_os = "macos")]
mod imp {
    use std::mem::{size_of, MaybeUninit};

    pub fn start_time(pid: u32) -> String {
        let mut info = MaybeUninit::<libc::proc_bsdinfo>::zeroed();
        let size = size_of::<libc::proc_bsdinfo>() as libc::c_int;
        let n = unsafe {
            libc::proc_pidinfo(
                pid as libc::c_int,
                libc::PROC_PIDTBSDINFO,
                0,
                info.as_mut_ptr().cast(),
                size,
            )
        };
        if n != size {
            return String::new();
        }
        let info = unsafe { info.assume_init() };
        format!("{}.{:06}", info.pbi_start_tvsec, info.pbi_start_tvusec)
    }

    pub fn args(pid: u32) -> Vec<String> {
        let mut mib = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid as libc::c_int];
        let mut len: libc::size_t = 0;
        let query = |buf: *mut libc::c_void, len: &mut libc::size_t, mib: &mut [libc::c_int; 3]| unsafe {
            libc::sysctl(mib.as_mut_ptr(), 3, buf, len, std::ptr::null_mut(), 0)
        };
        if query(std::ptr::null_mut(), &mut len, &mut mib) != 0 || len < 4 {
            return Vec::new();
        }
        let mut buf = vec![0u8; len];
        if query(buf.as_mut_ptr().cast(), &mut len, &mut mib) != 0 {
            return Vec::new();
        }
        buf.truncate(len);
        let argc = i32::from_ne_bytes([buf[0], buf[1], buf[2], buf[3]]).max(0) as usize;
        let mut rest = &buf[4..];
        let skip = rest.iter().position(|&b| b == 0).unwrap_or(rest.len());
        rest = &rest[skip..];
        let start = rest.iter().position(|&b| b != 0).unwrap_or(rest.len());
        rest[start..]
            .split(|&b| b == 0)
            .take(argc)
            .map(|a| String::from_utf8_lossy(a).into_owned())
            .collect()
    }
}

#[cfg(all(unix, not(target_os = "macos")))]
mod imp {
    pub fn start_time(pid: u32) -> String {
        let Ok(stat) = std::fs::read_to_string(format!("/proc/{pid}/stat")) else {
            return String::new();
        };
        stat.rsplit_once(')')
            .and_then(|(_, rest)| rest.split_whitespace().nth(19))
            .unwrap_or_default()
            .to_string()
    }

    pub fn args(pid: u32) -> Vec<String> {
        std::fs::read(format!("/proc/{pid}/cmdline"))
            .map(|raw| {
                raw.split(|&b| b == 0)
                    .filter(|a| !a.is_empty())
                    .map(|a| String::from_utf8_lossy(a).into_owned())
                    .collect()
            })
            .unwrap_or_default()
    }
}

#[cfg(windows)]
mod imp {
    use windows_sys::Win32::Foundation::{CloseHandle, FILETIME};
    use windows_sys::Win32::System::Threading::{
        GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
    };

    pub fn start_time(pid: u32) -> String {
        let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if handle.is_null() {
            return String::new();
        }
        let zero = FILETIME {
            dwLowDateTime: 0,
            dwHighDateTime: 0,
        };
        let (mut created, mut exited, mut kernel, mut user) = (zero, zero, zero, zero);
        let ok =
            unsafe { GetProcessTimes(handle, &mut created, &mut exited, &mut kernel, &mut user) };
        unsafe { CloseHandle(handle) };
        if ok == 0 || exited.dwLowDateTime != 0 || exited.dwHighDateTime != 0 {
            return String::new();
        }
        (((created.dwHighDateTime as u64) << 32) | created.dwLowDateTime as u64).to_string()
    }

    pub fn args(_pid: u32) -> Vec<String> {
        Vec::new()
    }

    pub fn parent() -> u32 {
        use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
        use windows_sys::Win32::System::Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
            TH32CS_SNAPPROCESS,
        };
        let me = std::process::id();
        let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
        if snapshot == INVALID_HANDLE_VALUE {
            return 0;
        }
        let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
        entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut parent = 0;
        let mut more = unsafe { Process32FirstW(snapshot, &mut entry) } != 0;
        while more {
            if entry.th32ProcessID == me {
                parent = entry.th32ParentProcessID;
                break;
            }
            more = unsafe { Process32NextW(snapshot, &mut entry) } != 0;
        }
        unsafe { CloseHandle(snapshot) };
        parent
    }
}

pub fn start_time(pid: u32) -> String {
    imp::start_time(pid)
}

pub fn args(pid: u32) -> Vec<String> {
    imp::args(pid)
        .join(" ")
        .split_whitespace()
        .map(str::to_string)
        .collect()
}

pub fn alive(pid: u32) -> bool {
    #[cfg(unix)]
    {
        unsafe { libc::kill(pid as libc::pid_t, 0) == 0 }
    }
    #[cfg(windows)]
    {
        !start_time(pid).is_empty()
    }
}

pub fn parent() -> u32 {
    #[cfg(unix)]
    {
        unsafe { libc::getppid() as u32 }
    }
    #[cfg(windows)]
    {
        imp::parent()
    }
}
