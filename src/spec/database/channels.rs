use super::*;

async fn reference(w: World, raw: &str, expected: Option<&str>) -> Result<()> {
    w.admin("addchannel").await?;
    w.reply("getChat", json!({"username":"mychannel","title":"A < B"}));
    w.reply("getChatMember", json!({"status":"administrator"}));
    w.text(ADMIN, raw).await?;
    let row: Option<(String, String, String, i64)> = sqlx::query_as(
        "SELECT chat_ref,title,invite_link,added_by FROM mediahub_force_sub_channels",
    )
    .fetch_optional(w.db())
    .await?;
    match expected {
        Some(name) => {
            assert_eq!(w.one("getChat")["chat_id"], name);
            assert_eq!(
                w.one("getChatMember"),
                json!({"chat_id":name,"user_id":7878})
            );
            assert_eq!(
                row,
                Some((
                    name.into(),
                    "A < B".into(),
                    "https://t.me/mychannel".into(),
                    ADMIN
                ))
            );
            assert!(w.calls("createChatInviteLink").is_empty());
            let panel = w.calls("editMessageText").pop().unwrap();
            assert_eq!(
                panel["reply_markup"]["inline_keyboard"][0][0]["text"],
                "❌ A < B"
            );
        }
        None => {
            assert!(row.is_none());
            assert!(w.calls("getChat").is_empty());
            assert!(w.app.pending.get("admin:43").is_some());
        }
    }
    Ok(())
}
db_cases! { reference;
    handle("@mychannel",Some("@mychannel"));
    bare_word("mychannel",None);
    https_link("https://t.me/mychannel",Some("@mychannel"));
    http_link("http://t.me/mychannel",Some("@mychannel"));
    short_link("t.me/mychannel",Some("@mychannel"));
    private_id("-1001234567890",Some("-1001234567890"));
    public_id("1001234567890",Some("1001234567890"));
    empty("",None);
    whitespace("   ",None);
    empty_handle("@",None);
    spaced_handle("@my channel",None);
    two_signs("--1001234567890",None);
    superscript("²",None);
    cyrillic_handle("@канал",None);
    overflow("9223372036854775808",None);
    zero("0",None);
}

async fn invite(
    w: World,
    role: &str,
    current: Option<&str>,
    new: Option<&str>,
    should_save: bool,
) -> Result<()> {
    w.admin("addchannel").await?;
    w.reply("getChat", json!({"title":"Kanal","invite_link":current}));
    w.reply("getChatMember", json!({"status":role}));
    w.reply("createChatInviteLink", json!({"invite_link":new}));
    w.text(ADMIN, "-1009876").await?;
    let saved: Option<String> =
        sqlx::query_scalar("SELECT invite_link FROM mediahub_force_sub_channels")
            .fetch_optional(w.db())
            .await?;
    assert_eq!(
        saved.as_deref(),
        if should_save { current.or(new) } else { None }
    );
    assert_eq!(
        w.calls("createChatInviteLink").len(),
        usize::from(current.is_none() && role != "member")
    );
    assert_eq!(w.app.pending.get("admin:43").is_none(), should_save);
    Ok(())
}
db_cases! { invite;
    reuse_invitation("administrator",Some("https://t.me/+ABC"),None,true);
    owner_creates_invitation("creator",None,Some("https://t.me/+ABC"),true);
    missing_invitation("administrator",None,None,false);
    missing_permissions("member",None,Some("https://t.me/+ABC"),false);
}

const CHANNEL: &str =
    "INSERT INTO mediahub_force_sub_channels(chat_ref,added_by,title) VALUES ('@news',43,'News')";
async fn membership(w: World, status: &str, member: Option<bool>, allowed: bool) -> Result<()> {
    w.sql(CHANNEL).await?;
    w.reply("getChatMember", json!({"status":status,"is_member":member}));
    assert_eq!(w.app.subscribed(USER, Some(USER)).await?, allowed);
    assert_eq!(
        w.one("getChatMember"),
        json!({"user_id":USER,"chat_id":"@news"})
    );
    if allowed {
        assert!(w.calls("sendMessage").is_empty());
    } else {
        let prompt = w.one("sendMessage");
        assert_eq!(prompt["text"], w.app.text("force_sub_prompt").await);
        let rows = &prompt["reply_markup"]["inline_keyboard"];
        assert_eq!(rows[0][0], json!({"text":"News","url":"https://t.me/news"}));
        assert_eq!(rows[1][0]["callback_data"], "force_sub_check");
    }
    Ok(())
}
db_cases! { membership;
    joined("member",None,true);
    owner("creator",None,true);
    privileged("administrator",None,true);
    restricted_joined("restricted",Some(true),true);
    restricted_left("restricted",Some(false),false);
    left("left",None,false);
    banned("kicked",None,false);
    unknown("unknown",None,false);
}

async fn skip(w: World, id: i64, registered: bool) -> Result<()> {
    if registered {
        w.sql(CHANNEL).await?;
    }
    assert!(w.app.subscribed(id, Some(id)).await?);
    assert!(w.calls("getChatMember").is_empty());
    Ok(())
}
db_cases! { skip;
    no_channels(USER,false);
    admin_exempt(ADMIN,true);
}

async fn recheck(w: World, joined: bool) -> Result<()> {
    w.sql(CHANNEL).await?;
    w.reply("getChatMember", json!({"status":"left"}));
    assert!(!w.app.subscribed(USER, None).await?);
    assert!(w.calls("sendMessage").is_empty());
    if !joined {
        w.reply("getChatMember", json!({"status":"left"}));
    }
    w.app
        .handle(callback(USER, USER, "force_sub_check"))
        .await?;
    assert_eq!(w.calls("getChatMember").len(), 2);
    assert_eq!(w.one("answerCallbackQuery")["callback_query_id"], "cb");
    let key = if joined {
        "force_sub_confirmed"
    } else {
        "force_sub_prompt"
    };
    assert_eq!(w.one("sendMessage")["text"], w.app.text(key).await);
    Ok(())
}
db_cases! { recheck;
    join_then_recheck(true);
    still_missing(false);
}

async fn remove(w: World, button: &str, expected: &[&str]) -> Result<()> {
    w.sql("INSERT INTO mediahub_force_sub_channels(channel_id,chat_ref,added_by) VALUES (22,'@second',43),(11,'@first',43)").await?;
    w.admin(button).await?;
    let rows: Vec<String> =
        sqlx::query_scalar("SELECT chat_ref FROM mediahub_force_sub_channels ORDER BY channel_id")
            .fetch_all(w.db())
            .await?;
    assert_eq!(rows, expected);
    assert_eq!(w.one("editMessageText")["message_id"], 88);
    Ok(())
}
db_cases! { remove;
    delete_by_id("rmchannelid:22",&["@first"]);
    deleted_button_keeps_replacement("rmchannelid:16",&["@first","@second"]);
}
