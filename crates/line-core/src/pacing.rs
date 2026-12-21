use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub trait Rng: Send {
    fn random(&mut self) -> f64;

    fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }

    fn normalvariate(&mut self, mu: f64, sigma: f64) -> f64 {
        let magic = 4.0 * (-0.5f64).exp() / 2.0f64.sqrt();
        loop {
            let u1 = self.random();
            let u2 = 1.0 - self.random();
            let z = magic * (u1 - 0.5) / u2;
            if z * z / 4.0 <= -u2.ln() {
                return mu + z * sigma;
            }
        }
    }

    fn lognormvariate(&mut self, mu: f64, sigma: f64) -> f64 {
        self.normalvariate(mu, sigma).exp()
    }
}

pub struct SystemRandom;

impl Rng for SystemRandom {
    fn random(&mut self) -> f64 {
        let mut buf = [0u8; 8];
        getrandom::fill(&mut buf[1..]).expect("os random source");
        (u64::from_be_bytes(buf) >> 3) as f64 * 2f64.powi(-53)
    }
}

pub fn parse_range<const N: usize>(raw: Option<&str>, default: [f64; N]) -> [f64; N] {
    let Some(raw) = raw.filter(|r| !r.is_empty()) else {
        return default;
    };
    let vals: Result<Vec<f64>, _> = raw
        .split(',')
        .map(|x| x.trim().replace('_', "").parse())
        .collect();
    vals.ok().and_then(|v| v.try_into().ok()).unwrap_or(default)
}

fn env_range<const N: usize>(name: &str, default: [f64; N]) -> [f64; N] {
    parse_range(std::env::var(name).ok().as_deref(), default)
}

pub struct Pacer {
    pub enabled: bool,
    pub action: [f64; 2],
    pub read_reply: [f64; 2],
    pub typing_cps: [f64; 2],
    pub typing_max: f64,
    pub unsend: [f64; 2],
    pub scroll: [f64; 2],
    pub thumbnail: [f64; 2],
    pub attach: [f64; 2],
    pub distraction: [f64; 3],
    rng: Mutex<Box<dyn Rng>>,
    sleep: Box<dyn Fn(f64) + Send + Sync>,
    clock: Box<dyn Fn() -> f64 + Send + Sync>,
    last_read: Mutex<HashMap<String, f64>>,
}

impl Default for Pacer {
    fn default() -> Self {
        let start = Instant::now();
        Self::new(
            None,
            Box::new(SystemRandom),
            Box::new(|s| std::thread::sleep(Duration::from_secs_f64(s))),
            Box::new(move || start.elapsed().as_secs_f64()),
        )
    }
}

impl Pacer {
    pub fn new(
        enabled: Option<bool>,
        rng: Box<dyn Rng>,
        sleep: Box<dyn Fn(f64) + Send + Sync>,
        clock: Box<dyn Fn() -> f64 + Send + Sync>,
    ) -> Self {
        let enabled = enabled.unwrap_or_else(|| {
            let v = std::env::var("LINE_PACING").unwrap_or_else(|_| "1".into());
            !matches!(v.as_str(), "0" | "false" | "off" | "no")
        });
        Self {
            enabled,
            action: env_range("LINE_DELAY_ACTION", [0.8, 2.5]),
            read_reply: env_range("LINE_DELAY_READ_REPLY", [2.0, 4.0]),
            typing_cps: env_range("LINE_TYPING_CPS", [5.0, 8.0]),
            typing_max: env_range("LINE_TYPING_MAX", [8.0])[0],
            unsend: env_range("LINE_DELAY_UNSEND", [1.0, 2.0]),
            scroll: env_range("LINE_DELAY_SCROLL", [0.6, 1.8]),
            thumbnail: env_range("LINE_DELAY_THUMBNAIL", [0.3, 1.0]),
            attach: env_range("LINE_DELAY_ATTACH", [1.5, 4.0]),
            distraction: env_range("LINE_DELAY_DISTRACTION", [0.08, 1.0, 3.0]),
            rng: Mutex::new(rng),
            sleep,
            clock,
            last_read: Mutex::new(HashMap::new()),
        }
    }

    fn with_rng<T>(&self, f: impl FnOnce(&mut dyn Rng) -> T) -> T {
        f(self.rng.lock().unwrap().as_mut())
    }

    pub fn sample(&self, [lo, hi]: [f64; 2]) -> f64 {
        if hi <= lo {
            return lo.max(0.0);
        }
        let span = hi - lo;
        self.with_rng(|rng| {
            for _ in 0..4 {
                let x = rng.lognormvariate(0.35f64.ln(), 0.55);
                if x <= 1.0 {
                    return lo + x * span;
                }
            }
            lo + rng.uniform(0.6, 1.0) * span
        })
    }

    fn maybe_distraction(&self) -> f64 {
        let [p, lo, hi] = self.distraction;
        self.with_rng(|rng| {
            if rng.random() < p {
                rng.uniform(lo, hi)
            } else {
                0.0
            }
        })
    }

    fn wait(&self, seconds: f64) -> f64 {
        if !self.enabled {
            return 0.0;
        }
        if seconds > 0.0 {
            (self.sleep)(seconds);
        }
        seconds
    }

    fn reading_left(&self, chat_id: &str) -> f64 {
        let read_at = self.last_read.lock().unwrap().get(chat_id).copied();
        match read_at {
            Some(at) => (self.sample(self.read_reply) - ((self.clock)() - at)).max(0.0),
            None => 0.0,
        }
    }

    pub fn before_action(&self) -> f64 {
        self.wait(self.sample(self.action) + self.maybe_distraction())
    }

    pub fn mark_read(&self, chat_id: &str) {
        let now = (self.clock)();
        self.last_read
            .lock()
            .unwrap()
            .insert(chat_id.to_string(), now);
    }

    pub fn typing_time(&self, text: &str) -> f64 {
        let [cps_lo, cps_hi] = self.typing_cps;
        let typing_max = self.typing_max;
        self.with_rng(|rng| {
            let cps = rng.uniform(cps_lo, cps_hi);
            let t = text.chars().count() as f64 / cps * rng.uniform(0.85, 1.2);
            let floor = rng.uniform(0.6, 1.4);
            let cap = typing_max * rng.uniform(0.75, 1.0);
            cap.min(floor.max(t))
        })
    }

    pub fn before_send(&self, chat_id: &str, text: &str) -> f64 {
        let wait = self.typing_time(text) + self.reading_left(chat_id);
        self.wait(wait + self.maybe_distraction())
    }

    pub fn before_scroll(&self) -> f64 {
        self.wait(self.sample(self.scroll) + self.maybe_distraction())
    }

    pub fn before_thumbnail(&self) -> f64 {
        self.wait(self.sample(self.thumbnail))
    }

    pub fn before_attach(&self, chat_id: &str) -> f64 {
        let wait = self.sample(self.attach) + self.reading_left(chat_id);
        self.wait(wait + self.maybe_distraction())
    }

    pub fn before_unsend(&self) -> f64 {
        self.wait(self.sample(self.unsend))
    }
}
