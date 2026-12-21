use crate::pyjson::repr_str;
use crate::transport::server::DEFAULT_PORT;

const WIDTH: usize = 78;
const CHOICES: [&str; 3] = ["stdio", "sse", "http"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Command {
    Serve {
        transport: String,
        host: String,
        port: u16,
    },
    Watch {
        claude_pid: u32,
    },
    Help(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Exit {
    pub code: i32,
    pub stderr: String,
}

pub fn env(name: &str) -> Option<String> {
    std::env::var(name)
        .ok()
        .filter(|v| !v.contains("${user_config.") && !v.is_empty())
}

pub fn usage(prog: &str) -> String {
    let lead = format!("usage: {prog} ");
    let parts = [
        "[-h]",
        "[--transport {stdio,sse,http}]",
        "[--host HOST]",
        "[--port PORT]",
    ];
    let mut lines = vec![lead.clone()];
    for part in parts {
        let line = lines.last_mut().expect("line");
        if line.len() + part.len() > WIDTH && line.trim_end() != lead.trim_end() {
            lines.push(format!("{}{part} ", " ".repeat(lead.len())));
        } else {
            line.push_str(part);
            line.push(' ');
        }
    }
    lines
        .iter()
        .map(|l| l.trim_end())
        .collect::<Vec<_>>()
        .join("\n")
}

fn help(prog: &str) -> String {
    format!(
        "{}\n\nLINE MCP server\n\noptions:\n  -h, --help            show this help message and exit\n  --transport {{stdio,sse,http}}\n  --host HOST           sse / http only\n  --port PORT           sse / http only\n",
        usage(prog)
    )
}

pub fn parse(
    prog: &str,
    args: &[String],
    get: &dyn Fn(&str) -> Option<String>,
) -> Result<Command, Exit> {
    let fail = |message: String| Exit {
        code: 2,
        stderr: format!("{}\n{prog}: error: {message}\n", usage(prog)),
    };
    if args.first().map(String::as_str) == Some("--watch") {
        if let Some(pid) = args.get(1).and_then(|p| p.parse().ok()) {
            return Ok(Command::Watch { claude_pid: pid });
        }
    }
    let mut transport = get("LINE_MCP_TRANSPORT").unwrap_or_else(|| "stdio".into());
    let mut host = get("LINE_MCP_HOST").unwrap_or_else(|| "127.0.0.1".into());
    let mut port_raw = get("LINE_MCP_PORT");
    let mut extra = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let arg = &args[i];
        i += 1;
        if arg == "-h" || arg == "--help" {
            return Ok(Command::Help(help(prog)));
        }
        let (flag, inline) = match arg.split_once('=') {
            Some((f, v)) if f.starts_with("--") => (f, Some(v.to_string())),
            _ => (arg.as_str(), None),
        };
        if !matches!(flag, "--transport" | "--host" | "--port") {
            extra.push(arg.clone());
            continue;
        }
        let value = match inline {
            Some(v) => v,
            None if i < args.len() && !args[i].starts_with('-') => {
                i += 1;
                args[i - 1].clone()
            }
            None => return Err(fail(format!("argument {flag}: expected one argument"))),
        };
        match flag {
            "--transport" => {
                if !CHOICES.contains(&value.as_str()) {
                    let choices = CHOICES.map(repr_str).join(", ");
                    return Err(fail(format!(
                        "argument --transport: invalid choice: {} (choose from {choices})",
                        repr_str(&value)
                    )));
                }
                transport = value;
            }
            "--host" => host = value,
            _ => port_raw = Some(value),
        }
    }
    if !extra.is_empty() {
        return Err(fail(format!("unrecognized arguments: {}", extra.join(" "))));
    }
    let port = match &port_raw {
        None => DEFAULT_PORT,
        Some(raw) => match raw.trim().parse::<u16>() {
            Ok(p) => p,
            Err(_) => {
                return Err(fail(format!(
                    "argument --port: invalid int value: {}",
                    repr_str(raw)
                )))
            }
        },
    };
    if !CHOICES.contains(&transport.as_str()) {
        return Err(fail(format!(
            "LINE_MCP_TRANSPORT must be stdio, sse or http (is {})",
            repr_str(&transport)
        )));
    }
    Ok(Command::Serve {
        transport,
        host,
        port,
    })
}
