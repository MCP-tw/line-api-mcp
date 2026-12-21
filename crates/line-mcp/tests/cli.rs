mod common;

use std::io::{BufRead, BufReader};
use std::process::{Command as Process, Stdio};

use common::fixture;
use line_mcp::cli::{parse, Command};
use tempfile::TempDir;

const PROG: &str = "mcp_server.py";

fn args(list: &[&str]) -> Vec<String> {
    list.iter().map(|s| s.to_string()).collect()
}

fn none(_: &str) -> Option<String> {
    None
}

fn binary(home: &TempDir, args: &[&str], env: &[(&str, &str)]) -> Process {
    let mut p = Process::new(env!("CARGO_BIN_EXE_line-mcp"));
    p.args(args)
        .env_clear()
        .env("HOME", home.path())
        .env("USERPROFILE", home.path())
        .envs(std::env::var_os("SystemRoot").map(|v| ("SystemRoot", v)))
        .env("LINE_CLIENT_DB", home.path().join("line.db"))
        .envs(env.iter().copied())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    p
}

#[test]
fn arguments() {
    assert_eq!(
        parse(PROG, &args(&[]), &none),
        Ok(Command::Serve {
            transport: "stdio".into(),
            host: "127.0.0.1".into(),
            port: 8765
        })
    );
    let env = |k: &str| match k {
        "LINE_MCP_TRANSPORT" => Some("sse".into()),
        "LINE_MCP_PORT" => Some("9000".into()),
        _ => None,
    };
    assert_eq!(
        parse(PROG, &args(&["--host", "0.0.0.0"]), &env),
        Ok(Command::Serve {
            transport: "sse".into(),
            host: "0.0.0.0".into(),
            port: 9000
        })
    );
    assert_eq!(
        parse(PROG, &args(&["--transport=http", "--port", "1"]), &env),
        Ok(Command::Serve {
            transport: "http".into(),
            host: "127.0.0.1".into(),
            port: 1
        })
    );
    assert_eq!(
        parse(PROG, &args(&["--watch", "42"]), &none),
        Ok(Command::Watch { claude_pid: 42 })
    );
    assert!(matches!(
        parse(PROG, &args(&["-h"]), &none),
        Ok(Command::Help(_))
    ));
}

#[test]
fn errors() {
    let fx = fixture("mcp_http.json");
    let ws = |k: &str| (k == "LINE_MCP_TRANSPORT").then(|| "ws".to_string());
    for (got, want) in [
        (parse(PROG, &args(&[]), &ws), &fx["bad_transport_env"]),
        (
            parse(PROG, &args(&["--transport", "ws"]), &none),
            &fx["bad_transport_arg"],
        ),
    ] {
        let e = got.unwrap_err();
        assert_eq!(e.code, want["code"]);
        assert_eq!(e.stderr.trim(), want["stderr"]);
    }
}

#[test]
fn process() {
    let fx = fixture("mcp_http.json");
    let home = tempfile::tempdir().unwrap();
    let out = binary(
        &home,
        &["--host", "0.0.0.0", "--transport", "sse"],
        &[("LINE_MCP_TOKEN", " ")],
    )
    .output()
    .unwrap();
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(
        String::from_utf8_lossy(&out.stderr).trim(),
        fx["open_without_token"]["stderr"]
    );

    let out = binary(&home, &["--transport", "ws"], &[]).output().unwrap();
    assert_eq!(out.status.code(), Some(2));
    let stderr = String::from_utf8_lossy(&out.stderr)
        .replace("line-mcp.exe", PROG)
        .replace("line-mcp", PROG);
    let want = fx["bad_transport_arg"]["stderr"].as_str().unwrap();
    assert_eq!(stderr.trim().lines().last(), want.lines().last());

    for (env, want) in [
        (
            vec![("LINE_MCP_TRANSPORT", "http"), ("LINE_MCP_PORT", "0")],
            fx["banner"].as_str().unwrap().lines().next().unwrap(),
        ),
        (
            vec![
                ("LINE_MCP_TRANSPORT", "sse"),
                ("LINE_MCP_PORT", "0"),
                ("LINE_MCP_TOKEN", "s3cret"),
            ],
            "LINE MCP server: http://127.0.0.1:<port>/sse (token required)",
        ),
    ] {
        let mut child = binary(&home, &[], &env).spawn().unwrap();
        let mut line = String::new();
        BufReader::new(child.stderr.take().unwrap())
            .read_line(&mut line)
            .unwrap();
        child.kill().unwrap();
        child.wait().unwrap();
        let port: String = line
            .split(':')
            .nth(3)
            .unwrap_or_else(|| panic!("{line}"))
            .chars()
            .take_while(char::is_ascii_digit)
            .collect();
        assert_eq!(line.trim().replace(&port, "<port>"), want);
    }
    assert!(!home.path().join(".line-client").exists());
}
