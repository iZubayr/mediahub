use crate::{
    App,
    media::{Item, Source, links},
    state::hash,
    telegram::stream,
};
use anyhow::{Context, Result};
use axum::{
    body::Body,
    extract::{Path, State},
    http::{Method, StatusCode, header},
    response::Response,
};
use futures_util::StreamExt;
use serde_json::{Value, json};
use std::{
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::time::timeout;
use uuid::Uuid;

#[cfg(test)]
#[path = "spec/tickets.rs"]
mod tickets;

#[derive(Clone)]
pub struct Ticket {
    pub item: Item,
    left: Arc<AtomicUsize>,
}
impl App {
    pub async fn inline_query(&self, q: &Value) -> Result<()> {
        let user = q["from"]["id"].as_i64().context("user")?;
        let mut param = "inline_help".to_owned();
        let mut label = "Instagram havolasini kiriting";
        let mut results = vec![];
        let query = links(q["query"].as_str().unwrap_or(""));
        if let [Ok(s)] = query.as_slice()
            && q["offset"].as_str().unwrap_or("").is_empty()
        {
            param = format!("inline_{}", Uuid::new_v4().simple());
            self.pending.put(format!("{user}:{param}"), s.link(), 300);
            label = "Botda yuklash";
            if let Ok(Ok(v)) = timeout(Duration::from_secs(8), self.inline_items(user, s)).await {
                results = v
            }
        }
        let _=self.tg("answerInlineQuery",json!({"inline_query_id":q["id"],"results":results,"cache_time":0,"is_personal":true,"button":{"text":label,"start_parameter":param}})).await;
        Ok(())
    }
    async fn inline_items(&self, user: i64, s: &Source) -> Result<Vec<Value>> {
        if !self.subscribed(user, None).await? || self.rate(user, 1).await?.is_some() {
            return Ok(vec![]);
        }
        let source = self.canonical_source(s).await?;
        let s = &source;
        let resolved = self.resolve(s, false).await?;
        if resolved.session {
            return Ok(vec![]);
        }
        let caption = self.caption(s).await;
        let mut result = vec![];
        for (i, it) in resolved.items.iter().take(50).enumerate() {
            if !it.valid() {
                continue;
            }
            let mut v = json!({"type":it.kind(),"id":hash(format!("{}:{i}",s.link())),"caption":caption,"parse_mode":"HTML","title":format!("Instagram: {} {}", if it.video { "Video" } else { "Rasm" }, i + 1)});
            let ttl = if s.story() && it.identity.is_empty() {
                0
            } else if s.story() {
                self.cfg.story_ttl
            } else {
                self.cfg.file_ttl
            };
            if let Some(file) = self.get_file(&self.cache_key(s, it), ttl).await {
                v[format!("{}_file_id", it.kind())] = json!(file)
            } else {
                let token = Uuid::new_v4().simple().to_string();
                self.tickets.put(
                    token.clone(),
                    Ticket {
                        item: it.clone(),
                        left: Arc::new(AtomicUsize::new(16)),
                    },
                    120,
                );
                let root = format!("{}/inline/media/{token}", self.cfg.base);
                if it.video {
                    v["video_url"] = json!(format!("{root}/video.mp4"));
                    v["mime_type"] = json!("video/mp4");
                } else {
                    v["photo_url"] = json!(format!("{root}/photo.jpg"))
                }
                v["thumbnail_url"] = json!(format!("{root}/thumbnail.jpg"));
            }
            result.push(v);
        }
        Ok(result)
    }
}
pub async fn relay(
    State(app): State<App>,
    Path((token, file)): Path<(String, String)>,
    method: Method,
) -> Result<Response, StatusCode> {
    let ticket = app
        .tickets
        .get(&token)
        .filter(|t| t.item.valid())
        .ok_or(StatusCode::NOT_FOUND)?;
    let preview = file == "thumbnail.jpg";
    if !preview
        && file
            != if ticket.item.video {
                "video.mp4"
            } else {
                "photo.jpg"
            }
    {
        return Err(StatusCode::NOT_FOUND);
    }
    let video = !preview && ticket.item.video;
    let builder = Response::builder()
        .header(
            header::CONTENT_TYPE,
            if video { "video/mp4" } else { "image/jpeg" },
        )
        .header(header::CACHE_CONTROL, "private, no-store")
        .header("X-Content-Type-Options", "nosniff");
    if method == Method::HEAD {
        return Ok(builder.body(Body::empty()).unwrap());
    }
    let slot = app
        .relays
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    ticket
        .left
        .try_update(Ordering::Relaxed, Ordering::Relaxed, |n| n.checked_sub(1))
        .map_err(|_| StatusCode::GONE)?;
    if preview {
        if let Some(url) = ticket.item.thumb
            && let Ok(r) = app.cdn_response(&url, None).await
            && let Ok(bytes) = crate::extract::bounded(r, 512 * 1024).await
            && bytes.starts_with(&[255, 216])
        {
            return Ok(builder.body(Body::from(bytes)).unwrap());
        }
        return Ok(builder
            .body(Body::from(
                &include_bytes!("../assets/inline-preview.jpg")[..],
            ))
            .unwrap());
    }
    let r = app
        .media_response(&ticket.item, None)
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;
    let max = if video {
        app.cfg.size
    } else {
        app.cfg.size.min(5 << 20)
    };
    if r.content_length().is_some_and(|n| n > max) {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    let stream = stream(r, max).map(move |b| {
        let _hold = &slot;
        b
    });
    Ok(builder.body(Body::from_stream(stream)).unwrap())
}
