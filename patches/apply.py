#!/usr/bin/env python3
"""Apply only the Ultra Performance mode to the matching Rustudio Android source."""
from pathlib import Path
import sys

if len(sys.argv) != 2:
    raise SystemExit("usage: apply.py <rustudio-source-dir>")

root = Path(sys.argv[1]).resolve()

def read(rel):
    path = root / rel
    if not path.is_file():
        raise SystemExit(f"missing source file: {path}")
    return path.read_text(encoding="utf-8")

def write(rel, value):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")

def replace_once(rel, old, new):
    value = read(rel)
    count = value.count(old)
    if count != 1:
        raise SystemExit(f"{rel}: expected one match, found {count}: {old[:100]!r}")
    write(rel, value.replace(old, new, 1))

# One saved switch controls all aggressive mobile performance settings.
settings = "crates/rustudio-core/src/rustudio_settings.rs"

replace_once(
    settings,
    '    Opt { key: "quality", cat: "Performance", label: "Graphics quality",',
    '''    Opt { key: "ultra_performance", cat: "Performance", label: "تخفيف قوي جداً", desc: "Reduces 3D resolution and visual effects, limits texture/decode memory, and lets the display use its highest supported refresh rate. Restart the app to apply all memory limits.", env: "RUSTUDIO_ULTRA_PERFORMANCE", kind: OptKind::Bool },
    Opt { key: "quality", cat: "Performance", label: "Graphics quality",''',
)

replace_once(
    settings,
    '''pub fn weak_gpu() -> bool {
    WEAK_GPU.load(std::sync::atomic::Ordering::Relaxed)
}''',
    '''pub fn weak_gpu() -> bool {
    WEAK_GPU.load(std::sync::atomic::Ordering::Relaxed)
}

/// The single aggressive mobile performance switch.
pub fn ultra_performance() -> bool {
    match env("RUSTUDIO_ULTRA_PERFORMANCE").as_deref() {
        Some("1") | Some("true") | Some("on") | Some("yes") => true,
        Some("0") | Some("false") | Some("off") | Some("no") => false,
        _ => saved("ultra_performance").and_then(|v| v.as_bool()).unwrap_or(false),
    }
}

/// Values forced by Ultra Performance. Explicit environment overrides still win.
fn ultra_choice(key: &str) -> Option<&'static str> {
    match key {
        "quality" => Some("manual"),
        "resolution" => Some("50"),
        "detail" => Some("low"),
        "ssao" => Some("off"),
        "shadows" => Some("off"),
        "grass" => Some("off"),
        "bloom" => Some("off"),
        "fps" => Some("unlimited"),
        "idle" => Some("pause"),
        _ => None,
    }
}''',
)

replace_once(
    settings,
    '''    let value = env(o.env)
        .or_else(|| saved(key)?.as_str().map(str::to_owned))
        .or_else(|| choice_default(key).map(str::to_owned));''',
    '''    let value = env(o.env)
        .or_else(|| {
            if ultra_performance() {
                ultra_choice(key).map(str::to_owned)
            } else {
                None
            }
        })
        .or_else(|| saved(key)?.as_str().map(str::to_owned))
        .or_else(|| choice_default(key).map(str::to_owned));''',
)

replace_once(
    settings,
    '''pub fn shown(o: &Opt) -> Shown {
    match o.key {
        key if o.cat == "Performance" => Shown::Choice(performance_choice(key)),''',
    '''pub fn shown(o: &Opt) -> Shown {
    match o.key {
        "ultra_performance" => Shown::Bool(ultra_performance()),
        key if o.cat == "Performance" => Shown::Choice(performance_choice(key)),''',
)

replace_once(
    settings,
    '''pub fn inactive(o: &Opt) -> Option<&'static str> {
    if o.key == "spin_guard"''',
    '''pub fn inactive(o: &Opt) -> Option<&'static str> {
    if ultra_performance() && o.cat == "Performance" && o.key != "ultra_performance" {
        return Some("Turn off Ultra Performance to edit individual performance settings.");
    }
    if o.key == "spin_guard"''',
)

replace_once(
    settings,
    '''pub fn bool_default(key: &str) -> bool {
    !matches!(key, "project_any_path" | "builtin_plugins")
}''',
    '''pub fn bool_default(key: &str) -> bool {
    !matches!(key, "project_any_path" | "builtin_plugins" | "ultra_performance")
}''',
)

replace_once(
    settings,
    '''const RESTART_KEYS: &[&str] = &["present", "builtin_plugins"];''',
    '''const RESTART_KEYS: &[&str] = &["present", "builtin_plugins", "ultra_performance"];''',
)

replace_once(
    settings,
    '''pub fn fps_limit() -> Option<f32> {
    let v = env("RUSTUDIO_PERF_FPS")
        .or_else(|| saved("fps")?.as_str().map(str::to_owned))
        .or_else(|| choice_default("fps").map(str::to_owned))?;
    parse_fps(&v)
}''',
    '''pub fn fps_limit() -> Option<f32> {
    if let Some(v) = env("RUSTUDIO_PERF_FPS") {
        return parse_fps(&v);
    }
    if ultra_performance() {
        // None lets Android pace to the display's supported refresh rate.
        return None;
    }
    let v = saved("fps")
        .and_then(|v| v.as_str().map(str::to_owned))
        .or_else(|| choice_default("fps").map(str::to_owned))?;
    parse_fps(&v)
}''',
)

replace_once(
    settings,
    '''    use serde_json::json;

    /// The Performance rows' platform defaults:''',
    '''    use serde_json::json;

    #[test]
    fn ultra_performance_has_one_aggressive_mobile_preset() {
        assert_eq!(ultra_choice("quality"), Some("manual"));
        assert_eq!(ultra_choice("resolution"), Some("50"));
        assert_eq!(ultra_choice("detail"), Some("low"));
        assert_eq!(ultra_choice("ssao"), Some("off"));
        assert_eq!(ultra_choice("shadows"), Some("off"));
        assert_eq!(ultra_choice("grass"), Some("off"));
        assert_eq!(ultra_choice("bloom"), Some("off"));
        assert_eq!(ultra_choice("fps"), Some("unlimited"));
        assert_eq!(ultra_choice("idle"), Some("pause"));
    }

    /// The Performance rows' platform defaults:''',
)

# Keep the existing 3D tools; reduce only the memory budgets while this switch is on.
gpu = "crates/rustudio-render/src/gpu_caps.rs"
replace_once(
    gpu,
    '''        texture_vram_budget_for(self.device_type, self.vram_bytes, self.weak_reason().is_some())
    }

    /// Starting maximum dimension''',
    '''        let budget = texture_vram_budget_for(self.device_type, self.vram_bytes, self.weak_reason().is_some());
        if rustudio_core::rustudio_settings::ultra_performance() {
            budget.min(192 * 1024 * 1024)
        } else {
            budget
        }
    }

    /// Starting maximum dimension''',
)
replace_once(
    gpu,
    '''    pub fn initial_texture_max_dim(&self) -> u32 {
        if self.is_low_vram() {''',
    '''    pub fn initial_texture_max_dim(&self) -> u32 {
        if rustudio_core::rustudio_settings::ultra_performance() {
            return 1024;
        }
        if self.is_low_vram() {''',
)
replace_once(
    gpu,
    '''    gui_vram_budget_for(dtype, vram, rustudio_core::rustudio_settings::weak_gpu())
}''',
    '''    let budget = gui_vram_budget_for(dtype, vram, rustudio_core::rustudio_settings::weak_gpu());
    if rustudio_core::rustudio_settings::ultra_performance() {
        budget.min(128 * 1024 * 1024)
    } else {
        budget
    }
}''',
)

# Reduce CPU-side decoded texture residency and simultaneous decode spikes.
assets = "crates/rustudio-core/src/assets.rs"
replace_once(
    assets,
    '''const LOOSE_PIXELS_BYTES: usize = 192 << 20;

/// Maximum background decodes in flight + waiting to upload at once.''',
    '''const LOOSE_PIXELS_BYTES: usize = 192 << 20;

fn loose_pixels_budget() -> usize {
    if crate::rustudio_settings::ultra_performance() { 64 << 20 } else { LOOSE_PIXELS_BYTES }
}

fn inflight_decode_limit() -> usize {
    if crate::rustudio_settings::ultra_performance() { 8 } else { MAX_INFLIGHT_DECODES }
}

/// Maximum background decodes in flight + waiting to upload at once.''',
)
assets_text = read(assets)
assets_text = assets_text.replace("self.loose_bytes <= LOOSE_PIXELS_BYTES", "self.loose_bytes <= loose_pixels_budget()")
assets_text = assets_text.replace("self.loose_bytes > LOOSE_PIXELS_BYTES", "self.loose_bytes > loose_pixels_budget()")
assets_text = assets_text.replace("self.decoding.len() + self.decoded.len() >= MAX_INFLIGHT_DECODES", "self.decoding.len() + self.decoded.len() >= inflight_decode_limit()")
write(assets, assets_text)

# Hide the quality-preset shortcuts while the single master switch owns them.
replace_once(
    "src/studio_settings.rs",
    '''            if o.key == "resolution" && !self.collapsed.contains(&(self.page, o.cat)) {''',
    '''            if o.key == "resolution" && !rs::ultra_performance() && !self.collapsed.contains(&(self.page, o.cat)) {''',
)

print("Ultra Performance mode applied.")
