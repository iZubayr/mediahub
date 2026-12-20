use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::collections::HashMap;

pub async fn restart(check: bool) -> Result<()> {
    let mut settings = HashMap::new();
    if std::path::Path::new(".env.deploy").is_file() {
        for pair in dotenvy::from_path_iter(".env.deploy")? {
            let (key, value) = pair.map_err(|_| anyhow::anyhow!("invalid deployment file"))?;
            settings.insert(key, value);
        }
    }
    let get = |k: &str| {
        std::env::var(k)
            .ok()
            .filter(|v| !v.is_empty())
            .or_else(|| settings.get(k).cloned())
            .unwrap_or_default()
    };
    let account = get("ALWAYSDATA_ACCOUNT");
    let token = get("ALWAYSDATA_API_TOKEN");
    ensure!(
        crate::config::identifier(&account) && !token.trim().is_empty(),
        "missing AlwaysData credentials"
    );
    let site = get("ALWAYSDATA_SITE_ID");
    let (kind, id) = if !site.is_empty() {
        ("site", site)
    } else {
        ("service", get("ALWAYSDATA_SERVICE_ID"))
    };
    let id = id.parse::<u64>().context("invalid AlwaysData target")?;
    ensure!(id > 0, "invalid target");
    if check {
        return Ok(());
    }
    let auth = format!("{token} account={account}");
    let http = crate::state::client()?;
    let target = format!("https://api.alwaysdata.com/v1/{kind}/{id}/");
    let config = http
        .get(&target)
        .basic_auth(&auth, Some(""))
        .send()
        .await?
        .error_for_status()?
        .json::<Value>()
        .await?;
    let cmd = config["command"]
        .as_str()
        .unwrap_or_default()
        .split_whitespace()
        .collect::<Vec<_>>();
    ensure!(
        matches!(
            cmd.as_slice(),
            ["./bin/mediahub" | "/home/zubayr/mediahub/bin/mediahub"]
                | [
                    "./bin/mediahub" | "/home/zubayr/mediahub/bin/mediahub",
                    "serve"
                ]
        ) && config["is_disabled"] != true
            && (kind != "site" || config["type"] == "user_program"),
        "check AlwaysData user program command"
    );
    http.post(format!("{target}restart/"))
        .basic_auth(auth, Some(""))
        .send()
        .await?
        .error_for_status()?;
    Ok(())
}
