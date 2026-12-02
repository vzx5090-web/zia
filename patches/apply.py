#!/usr/bin/env python3
"""Apply the Rustudio AI-agent patch to a clean checkout of the matching Android source."""
from pathlib import Path
import shutil
import sys

if len(sys.argv) != 2:
    raise SystemExit("usage: apply.py <rustudio-source-dir>")

root = Path(sys.argv[1]).resolve()
def read(rel):
    p = root / rel
    if not p.is_file():
        raise SystemExit(f"missing source file: {p}")
    return p.read_text(encoding="utf-8")

def write(rel, value):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(value, encoding="utf-8")

def replace_once(rel, old, new):
    value = read(rel)
    count = value.count(old)
    if count != 1:
        raise SystemExit(f"{rel}: expected one match, found {count}: {old[:90]!r}")
    write(rel, value.replace(old, new, 1))

# Add the native AI agent module.
agent_source = Path(__file__).with_name("ai_agent.rs").read_text(encoding="utf-8")
write("src/ai_agent.rs", agent_source)

# Compile the module into the editor.
replace_once(
    "src/lib.rs",
    "pub mod join_ui;\npub mod app;",
    "pub mod join_ui;\nmod ai_agent;\npub mod app;",
)

# Register it as a built-in native plugin. It is on by default and can be
# opened again from the persistent bottom-bar button after its dock is closed.
replace_once(
    "src/plugin_host/builtin_suite.rs",
    'pub const DRAGGERS_ID: &str = "rustudio_Draggers";',
    'pub const DRAGGERS_ID: &str = "rustudio_Draggers";\npub const AI_AGENT_ID: &str = crate::ai_agent::ID;',
)
replace_once(
    "src/plugin_host/builtin_suite.rs",
    "    DRAGGERS_ID,\n];",
    "    DRAGGERS_ID,\n    AI_AGENT_ID,\n];",
)
suite = read("src/plugin_host/builtin_suite.rs")
if "crate::ai_agent::plugin_entry()" not in suite:
    pos = suite.rfind("\n}")
    if pos < 0:
        raise SystemExit("could not find end of builtin_suite::register")
    suite = suite[:pos] + "\n\n    host.register_factory(crate::ai_agent::plugin_entry());" + suite[pos:]
    write("src/plugin_host/builtin_suite.rs", suite)

# Android starts the localhost-only MCP bridge automatically for the AI agent.
# Live Team Create writes remain disabled; ordinary local project edit/play/file
# tools are enabled and do not require a separate MCP confirmation dialog.
mcp = read("src/mcp/mod.rs")
replace_once(
    "src/mcp/mod.rs",
    "        self.settings = McpSettings::load(file.as_deref());",
    """        self.settings = McpSettings::load(file.as_deref());
        #[cfg(target_os = "android")]
        {
            self.settings.port = settings::DEFAULT_PORT;
            self.settings.require_token = true; // Keep the generated bearer token enabled.
            self.settings.groups.read = true;
            self.settings.groups.edit = true;
            self.settings.groups.play = true;
            self.settings.groups.places = true;
            self.settings.groups.live = false;
            self.settings.confirm = Confirm::Never;
        }""",
)
replace_once(
    "src/mcp/mod.rs",
    """        self.env_port = std::env::var("RUSTUDIO_MCP").ok().and_then(|v| match v.trim() {
            "" | "0" => None,
            "1" => Some(self.settings.port),
            p => p.parse().ok(),
        });""",
    """        self.env_port = std::env::var("RUSTUDIO_MCP").ok().and_then(|v| match v.trim() {
            "" | "0" => None,
            "1" => Some(self.settings.port),
            p => p.parse().ok(),
        });
        #[cfg(target_os = "android")]
        {
            self.env_port = Some(settings::DEFAULT_PORT);
        }""",
)

# Put Sign in on the left, search beside it, and keep the Rustudio logo/name
# visible on the same header row.
replace_once(
    "src/start_page.rs",
    """        ui.horizontal_centered(|ui| {
            crate::icons::logo(ui, 26.0);
            ui.add_space(4.0);
            ui.label(RichText::new("rustudio").size(16.0).strong().color(theme::TEXT));
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                let label = if self.game.account.signed_in() {
                    self.game.account.status_short().trim_start_matches("Roblox: ").to_string()
                } else {
                    "Sign in".to_string()
                };
                if ui
                    .add(egui::Button::new(RichText::new(label).color(theme::TEXT)).fill(theme::PANEL_ALT))
                    .on_hover_text("Roblox account")
                    .clicked()
                {
                    todo.push(Do::Account);
                }
                ui.add_space(8.0);
                ui.add(
                    egui::TextEdit::singleline(&mut self.start.search)
                        .hint_text("🔍  Search")
                        .desired_width(240.0),
                );
            });
        });""",
    """        ui.horizontal_centered(|ui| {
            let label = if self.game.account.signed_in() {
                self.game.account.status_short().trim_start_matches("Roblox: ").to_string()
            } else {
                "Sign in".to_string()
            };
            if ui
                .add(egui::Button::new(RichText::new(label).color(theme::TEXT)).fill(theme::PANEL_ALT))
                .on_hover_text("Roblox account")
                .clicked()
            {
                todo.push(Do::Account);
            }
            ui.add_space(8.0);
            ui.add(
                egui::TextEdit::singleline(&mut self.start.search)
                    .hint_text("🔍  Search")
                    .desired_width(240.0),
            );
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                crate::icons::logo(ui, 26.0);
                ui.add_space(4.0);
                ui.label(RichText::new("rustudio").size(16.0).strong().color(theme::TEXT));
            });
        });""",
)

# Defer the optional Studio content CDN download briefly after launch. It still
# downloads in the background and is available normally once the editor is
# opened, but no longer competes with the first home-screen frames.
android = read("src/android/mod.rs")
old = """    if jni::network_available().unwrap_or(true) {
        rustudio_core::studio_content::spawn_background_install_if_missing();
    } else {
        log::warn!("no network yet: Studio content download waits for one");
        let _ = std::thread::Builder::new().name("studio-content-wait".into()).spawn(|| {
            for _ in 0..180 {
                std::thread::sleep(std::time::Duration::from_secs(10));
                if jni::network_available().unwrap_or(true) {
                    log::info!("network is up: starting the Studio content download");
                    rustudio_core::studio_content::spawn_background_install_if_missing();
                    return;
                }
            }
            log::warn!("no network for half an hour: Studio content download left to the next launch");
        });
    }"""
new = """    let studio_content_network = jni::network_available().unwrap_or(true);
    let _ = std::thread::Builder::new().name("studio-content-startup".into()).spawn(move || {
        // Let the start page settle before the optional CDN installation begins.
        std::thread::sleep(std::time::Duration::from_secs(4));
        if studio_content_network {
            rustudio_core::studio_content::spawn_background_install_if_missing();
        } else {
            log::warn!("no network yet: Studio content download waits for one");
            for _ in 0..180 {
                std::thread::sleep(std::time::Duration::from_secs(10));
                if jni::network_available().unwrap_or(true) {
                    log::info!("network is up: starting the Studio content download");
                    rustudio_core::studio_content::spawn_background_install_if_missing();
                    return;
                }
            }
            log::warn!("network did not return during the Studio content wait");
        }
    });"""
if old not in android:
    raise SystemExit("src/android/mod.rs: startup content block did not match")
write("src/android/mod.rs", android.replace(old, new, 1))

print("Rustudio AI patch applied.")
