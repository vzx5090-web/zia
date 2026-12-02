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
start = android.find("    if jni::network_available().unwrap_or(true) {")
end = android.find("    // One request at start", start)
if start < 0 or end < 0:
    raise SystemExit("src/android/mod.rs: startup content block anchors did not match")
new_block = """    let studio_content_network = jni::network_available().unwrap_or(true);
    let _ = std::thread::Builder::new().name("studio-content-startup".into()).spawn(move || {
        // Let the start page settle before optional CDN work competes for resources.
        std::thread::sleep(std::time::Duration::from_secs(12));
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
            log::warn!("no network for half an hour: Studio content download left to the next launch");
        }
    });
"""
android = android[:start] + new_block + android[end:]
write("src/android/mod.rs", android)


# Keep the heavy 3D renderer out of the idle Start Page. Build it on demand
# when the first place becomes visible, with the same GPU caps and quality path.
game = read("crates/rustudio-player/src/game.rs")
eager = """        let renderer = render_state.as_ref().map(|rs| {
            rustudio_render::gpu_health::watch(&rs.adapter, &rs.device);
            // Weak-GPU mode and the renderer's binding set (gpu_caps.rs),
            // before automatic_quality below takes its first level.
            let caps = rustudio_render::gpu_caps::GpuCaps::of_adapter(&rs.adapter, &rs.device);
            rustudio_core::rustudio_settings::set_weak_gpu(rustudio_render::gpu_caps::decide_lowend(&caps));
            // The driver's pipeline cache from the last run, before the
            // first pipelines are made (pipeline_cache.rs).
            rustudio_render::pipeline_cache::init(&rs.device, &rs.adapter.get_info(), rustudio_core::assets::cache_dir());
            let t0 = std::time::Instant::now();
            let r = Renderer::with_caps(&rs.device, &rs.queue, &caps);
            // (a phone shows black until the first frame: logcat
            // `RustStdoutStderr` tells how long the renderer took of it)
            if cfg!(target_os = "android") || std::env::var_os("RUSTUDIO_STARTUP_TRACE").is_some() {
                eprintln!("[startup] renderer built in {} ms", t0.elapsed().as_millis());
            }
            r
        });"""
if eager not in game:
    raise SystemExit("Game::new eager renderer block did not match")
game = game.replace(eager, "        let renderer = None;", 1)
needle = "\n}\n\nfn timestamp()"
method = """
    /// Builds the 3D renderer only when a project is shown. On Android the
    /// Start Page has no 3D scene, so keeping these pipelines and GPU caches
    /// alive during the idle home screen only wastes memory and frame time.
    pub fn ensure_renderer(&mut self) {
        if self.renderer.is_some() {
            return;
        }
        let renderer = {
            let Some(rs) = self.render_state.as_ref() else {
                return;
            };
            rustudio_render::gpu_health::watch(&rs.adapter, &rs.device);
            let caps = rustudio_render::gpu_caps::GpuCaps::of_adapter(&rs.adapter, &rs.device);
            rustudio_core::rustudio_settings::set_weak_gpu(rustudio_render::gpu_caps::decide_lowend(&caps));
            rustudio_render::pipeline_cache::init(&rs.device, &rs.adapter.get_info(), rustudio_core::assets::cache_dir());
            let t0 = std::time::Instant::now();
            let renderer = Renderer::with_caps(&rs.device, &rs.queue, &caps);
            if cfg!(target_os = "android") || std::env::var_os("RUSTUDIO_STARTUP_TRACE").is_some() {
                eprintln!("[startup] renderer built in {} ms", t0.elapsed().as_millis());
            }
            renderer
        };
        self.renderer = Some(renderer);
    }

    /// Releases renderer-owned GPU resources while the editor returns to
    /// the Start Page. The wgpu device stays alive for the app UI.
    pub fn release_renderer(&mut self) {
        self.renderer = None;
    }
"""
if needle not in game:
    raise SystemExit("Game impl closing marker did not match")
game=game.replace(needle,"\n"+method+"}\n\nfn timestamp()",1);
write("crates/rustudio-player/src/game.rs",game);

# The standalone player has no idle Start Page: keep its renderer eager.
replace_once(
    "crates/rustudio-player/src/player_app.rs",
    "        let mut game = Game::new(rs);",
    """        let mut game = Game::new(rs);
        if !run.no_render {
            game.ensure_renderer();
        }""",
)

# The lack of an initialized renderer is now intentional on the Start Page.
replace_once(
    "src/app.rs",
    "if ed.game.renderer.is_none() && !ed.harness.run.no_render {",
    "if ed.game.render_state.is_none() && !ed.harness.run.no_render {",
)
# The start page returns early. Ensure the renderer only after it is no longer
# active, before any project viewport code runs.
replace_once(
    "src/app.rs",
    '        self.watchdog.stage("scene synchronization", "dock UI and GPU viewport preparation");',
    """        if !ed.harness.run.no_render {
            ed.game.ensure_renderer();
        }
        self.watchdog.stage("scene synchronization", "dock UI and GPU viewport preparation");""",
)
# Closing a place frees the renderer immediately rather than retaining the
# project's GPU caches behind the home screen.
replace_once(
    "src/start_page.rs",
    """    pub fn show_start_page(&mut self) {
        self.start.visible = true;""",
    """    pub fn show_start_page(&mut self) {
        self.game.release_renderer();
        self.start.visible = true;""",
)

print("Rustudio AI patch applied.")
