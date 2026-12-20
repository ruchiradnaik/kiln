"""Writes the Kiln app's pages into desktop/ui/ for the Tauri shell: the same pages the pywebview windows load (fonts inlined), with a
shim at the top that gives them the `window.pywebview.api` they call, backed by the shell's `bridge` command. Run with Kiln installed
(`pip install -e .`); tauri.conf.json runs it before every build."""

from pathlib import Path

from kiln import desktop

SHIM = """<script>
// Kiln desktop app: the pages call window.pywebview.api.<method>(...args), as in the pywebview windows; here each call goes through
// the shell to the Python engine (kiln app-bridge). The folder picker is the shell's own.
(() => {
  const T = window.__TAURI__;
  if (!T || window.pywebview) return;
  const win = T.webviewWindow.getCurrentWebviewWindow().label;
  const own = ["pick_folder", "pick_files"]; // the system's file dialogs belong to the shell
  const call = (method, args) => (own.includes(method) ? T.core.invoke(method) : T.core.invoke("bridge", { window: win, method, args }));
  window.pywebview = { api: new Proxy({}, { get: (_, method) => (...args) => call(method, args) }) };
  addEventListener("DOMContentLoaded", () => dispatchEvent(new Event("pywebviewready")));
})();
</script>"""

out = Path(__file__).parent / "ui"
out.mkdir(exist_ok=True)
for name, page in (("index.html", "index.html"), ("chat.html", "chat.html")):
    (out / name).write_text(desktop.page(page).replace("<head>", "<head>" + SHIM, 1))
print(f"kiln: pages written to {out}")
