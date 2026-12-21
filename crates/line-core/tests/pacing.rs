use line_core::pacing::{parse_range, Pacer, Rng};
use serde_json::Value;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

fn fixture() -> Value {
    let path = format!("{}/../../fixtures/pacing.json", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn floats(v: &Value) -> Vec<f64> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|x| x.as_f64().unwrap())
        .collect()
}

struct Replay {
    seq: Vec<f64>,
    draws: Arc<AtomicUsize>,
}

impl Rng for Replay {
    fn random(&mut self) -> f64 {
        let i = self.draws.fetch_add(1, Ordering::SeqCst);
        self.seq[i % self.seq.len()]
    }
}

fn assert_close(actual: f64, expected: &Value, what: &str) {
    let expected = expected.as_f64().unwrap();
    assert!(
        (actual - expected).abs() <= 1e-12 * expected.abs().max(1.0),
        "{what}: {actual} != {expected}"
    );
}

#[test]
fn pacer_matches_python() {
    let fx = fixture();
    let seq = floats(&fx["sequence"]);
    let clock = floats(&fx["clock"]);
    for run in fx["runs"].as_array().unwrap() {
        let draws = Arc::new(AtomicUsize::new(0));
        let sleeps = Arc::new(Mutex::new(Vec::new()));
        let ticks = AtomicUsize::new(0);
        let clock = clock.clone();
        let slept = sleeps.clone();
        let pacer = Pacer::new(
            Some(run["enabled"].as_bool().unwrap()),
            Box::new(Replay {
                seq: seq.clone(),
                draws: draws.clone(),
            }),
            Box::new(move |s| slept.lock().unwrap().push(s)),
            Box::new(move || clock[ticks.fetch_add(1, Ordering::SeqCst) % clock.len()]),
        );
        for call in run["calls"].as_array().unwrap() {
            let name = call["call"].as_str().unwrap();
            let args = call["args"].as_array().unwrap();
            let arg = |i: usize| args[i].as_str().unwrap();
            let result = match name {
                "before_action" => pacer.before_action(),
                "before_send" => pacer.before_send(arg(0), arg(1)),
                "before_scroll" => pacer.before_scroll(),
                "before_thumbnail" => pacer.before_thumbnail(),
                "before_attach" => pacer.before_attach(arg(0)),
                "before_unsend" => pacer.before_unsend(),
                "typing_time" => pacer.typing_time(arg(0)),
                "sample" => pacer.sample([args[0].as_f64().unwrap(), args[1].as_f64().unwrap()]),
                "mark_read" => {
                    pacer.mark_read(arg(0));
                    continue;
                }
                other => panic!("{other}"),
            };
            assert_close(result, &call["result"], name);
        }
        let sleeps = sleeps.lock().unwrap();
        let expected = run["sleeps"].as_array().unwrap();
        assert_eq!(sleeps.len(), expected.len());
        for (a, e) in sleeps.iter().zip(expected) {
            assert_close(*a, e, "sleep");
        }
        assert_eq!(
            draws.load(Ordering::SeqCst) as u64,
            run["rng_draws"].as_u64().unwrap()
        );
    }
}

#[test]
fn ranges_match_python() {
    for case in fixture()["ranges"].as_array().unwrap() {
        let raw = case["raw"].as_str();
        let default = floats(&case["default"]);
        let result = match default.len() {
            1 => parse_range(raw, [default[0]]).to_vec(),
            2 => parse_range(raw, [default[0], default[1]]).to_vec(),
            _ => parse_range(raw, [default[0], default[1], default[2]]).to_vec(),
        };
        assert_eq!(result, floats(&case["result"]), "{raw:?}");
    }
}
