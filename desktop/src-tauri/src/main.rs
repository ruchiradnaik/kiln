// The Kiln desktop app (PLAN_DESKTOP_APP.md): windows, the tray and the Dock, around the Python engine. The engine is
// `kiln app-bridge`, started here; every call a page makes goes to it as one JSON line, and the answer comes back the same way.
// Window effects (open the chat, show or hide Settings, quit, restart) come from the engine as lines of their own.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::Duration;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::DialogExt;

#[derive(Default)]
struct Engine {
    stdin: Mutex<Option<ChildStdin>>,
    child: Mutex<Option<Child>>,
    pending: Mutex<HashMap<u64, mpsc::Sender<Value>>>,
    next: AtomicU64,
}

impl Engine {
    fn call(&self, window: &str, method: &str, args: Vec<Value>) -> Result<Value, String> {
        let id = self.next.fetch_add(1, Ordering::SeqCst) + 1;
        let (tx, rx) = mpsc::channel();
        self.pending.lock().unwrap().insert(id, tx);
        let line = json!({"id": id, "window": window, "method": method, "args": args}).to_string() + "\n";
        {
            let mut stdin = self.stdin.lock().unwrap();
            let pipe = stdin.as_mut().ok_or("Kiln's engine is not running")?;
            pipe.write_all(line.as_bytes()).and_then(|_| pipe.flush()).map_err(|e| e.to_string())?;
        }
        let answer = rx.recv_timeout(Duration::from_secs(600)).map_err(|_| "Kiln's engine did not answer".to_string())?;
        match answer.get("error") {
            Some(e) => Err(e.as_str().unwrap_or("failed").to_string()),
            None => Ok(answer.get("result").cloned().unwrap_or(Value::Null)),
        }
    }
}

fn home() -> PathBuf {
    PathBuf::from(std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")).unwrap_or_default())
}

// The `kiln` the installer put in ~/.local/bin (uv's tool bin); KILN_BIN overrides it for development.
fn kiln_bin() -> String {
    if let Ok(p) = std::env::var("KILN_BIN") {
        return p;
    }
    let exe = if cfg!(windows) { "kiln.exe" } else { "kiln" };
    let p = home().join(".local").join("bin").join(exe);
    if p.exists() { p.to_string_lossy().into_owned() } else { exe.to_string() }
}

// GUI apps do not get the shell's PATH (docker, gh, claude), so on macOS and Linux the engine starts through a login shell,
// as the old app did. shortcut: paths are single-quoted, so a path with a single quote in it breaks; quote properly if one shows up.
fn spawn_engine() -> std::io::Result<Child> {
    let kiln = kiln_bin();
    let cfg = std::env::var("KILN_CONFIG").ok();
    let log = OpenOptions::new().create(true).append(true).open(home().join(".kiln").join("app.log"))
        .or_else(|_| OpenOptions::new().create(true).append(true).open(std::env::temp_dir().join("kiln-app.log")))?;
    let mut cmd = if cfg!(windows) {
        let mut c = Command::new(&kiln);
        if let Some(c2) = &cfg { c.args(["-c", c2]); }
        c.arg("app-bridge");
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        c
    } else {
        let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/zsh".into());
        let mut script = format!("exec '{}'", kiln);
        if let Some(c2) = &cfg { script += &format!(" -c '{}'", c2); }
        script += " app-bridge";
        let mut c = Command::new(shell);
        c.args(["-ilc", &script]);
        c
    };
    cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::from(log)).spawn()
}

fn window(app: &AppHandle, name: &str) {
    if let Some(w) = app.get_webview_window(name) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        return;
    }
    let (title, page, w, h) = if name == "chat" { ("Kiln", "chat.html", 1080.0, 780.0) } else { ("Kiln settings", "index.html", 1180.0, 800.0) };
    let _ = WebviewWindowBuilder::new(app, name, WebviewUrl::App(page.into()))
        .title(title)
        .inner_size(w, h)
        .min_inner_size(if name == "chat" { 560.0 } else { 960.0 }, if name == "chat" { 420.0 } else { 660.0 })
        .background_color(tauri::window::Color(11, 25, 27, 255))
        .build();
}

fn effect(app: &AppHandle, v: &Value) {
    let target = v.get("window").and_then(Value::as_str).unwrap_or("");
    match v.get("effect").and_then(Value::as_str).unwrap_or("") {
        "open" | "show" => window(app, target),
        "hide" => {
            if let Some(w) = app.get_webview_window(target) {
                let _ = w.hide();
            }
        }
        "quit" => app.exit(0),
        "restart" => app.restart(),
        _ => {}
    }
}

fn start_engine(app: &AppHandle, engine: Arc<Engine>) {
    let mut child = match spawn_engine() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("kiln: could not start the engine: {e}");
            return window(app, "settings");
        }
    };
    *engine.stdin.lock().unwrap() = child.stdin.take();
    let out = child.stdout.take();
    *engine.child.lock().unwrap() = Some(child);
    let (app2, eng2) = (app.clone(), engine.clone());
    std::thread::spawn(move || {
        for line in BufReader::new(out.unwrap()).lines().map_while(Result::ok) {
            let Ok(v) = serde_json::from_str::<Value>(&line) else { continue }; // a login shell may print a banner
            if let Some(id) = v.get("id").and_then(Value::as_u64) {
                if let Some(tx) = eng2.pending.lock().unwrap().remove(&id) {
                    let _ = tx.send(v);
                }
            } else if v.get("effect").is_some() {
                let a = app2.clone();
                let _ = app2.run_on_main_thread(move || effect(&a, &v));
            }
        }
    });
    let (app3, eng3) = (app.clone(), engine);
    std::thread::spawn(move || {
        // set up with This computer: the engine starts Kiln and opens the chat; otherwise the first window is setup
        let chat_first = eng3.call("app", "boot", vec![]).ok().and_then(|v| v.get("chat_first").and_then(Value::as_bool)).unwrap_or(false);
        if !chat_first {
            let a = app3.clone();
            let _ = app3.run_on_main_thread(move || window(&a, "settings"));
        }
    });
}

#[tauri::command]
async fn bridge(engine: State<'_, Arc<Engine>>, window: String, method: String, args: Vec<Value>) -> Result<Value, String> {
    let eng = engine.inner().clone();
    tauri::async_runtime::spawn_blocking(move || eng.call(&window, &method, args)).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn pick_folder(app: AppHandle) -> Option<String> {
    app.dialog().file().blocking_pick_folder().map(|p| p.to_string())
}

// Files to attach to a chat message; the engine copies them into the thread's folder.
#[tauri::command]
async fn pick_files(app: AppHandle) -> Vec<String> {
    app.dialog().file().blocking_pick_files().map(|v| v.into_iter().map(|p| p.to_string()).collect()).unwrap_or_default()
}

fn main() {
    let engine = Arc::new(Engine::default());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(engine.clone())
        .invoke_handler(tauri::generate_handler![bridge, pick_folder, pick_files])
        .setup(move |app| {
            let menu = Menu::with_items(app, &[
                &MenuItem::with_id(app, "chat", "Open chat", true, None::<&str>)?,
                &MenuItem::with_id(app, "settings", "Settings", true, None::<&str>)?,
                &MenuItem::with_id(app, "quit", "Quit Kiln", true, None::<&str>)?,
            ])?;
            TrayIconBuilder::with_id("kiln")
                .icon(app.default_window_icon().cloned().unwrap())
                .tooltip("Kiln")
                .menu(&menu)
                .on_menu_event(|app, ev| match ev.id().as_ref() {
                    "quit" => app.exit(0),
                    name => window(app, name),
                })
                .build(app)?;
            start_engine(app.handle(), engine.clone());
            Ok(())
        })
        .on_window_event(|w, ev| {
            if let WindowEvent::CloseRequested { api, .. } = ev {
                // closing hides: Kiln keeps working in the tray (DA-Q3). Setup before Kiln is set up is the one window that quits.
                let app = w.app_handle();
                if w.label() == "settings" && app.get_webview_window("chat").is_none() {
                    app.exit(0);
                } else {
                    api.prevent_close();
                    let _ = w.hide();
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("Kiln could not start");
    app.run(move |app, ev| match ev {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => window(app, if app.get_webview_window("chat").is_some() { "chat" } else { "settings" }),
        RunEvent::Exit => {
            // closing the engine's input stops Kiln (kiln serve) cleanly; then make sure it is gone
            let st = app.state::<Arc<Engine>>();
            st.stdin.lock().unwrap().take();
            let child = st.child.lock().unwrap().take();
            if let Some(mut c) = child {
                for _ in 0..30 {
                    if matches!(c.try_wait(), Ok(Some(_))) {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
                let _ = c.kill();
            }
        }
        _ => {}
    });
}
