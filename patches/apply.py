#!/usr/bin/env python3
"""Apply only the Ultra Performance option to the matching Rustudio Android source."""
from pathlib import Path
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
        raise SystemExit(f"{rel}: expected one match, found {count}: {old[:100]!r}")
    write(rel, value.replace(old, new, 1))

def replace_all(rel, old, new, expected):
    value = read(rel)
    count = value.count(old)
    if count != expected:
        raise SystemExit(f"{rel}: expected {expected} matches, found {count}: {old[:100]!r}")
    write(rel, value.replace(old, new))

# One persistent checkbox in the existing Performance settings category.
settings = "crates/rustudio-core/src/rustudio_settings.rs"
replace_once(
    settings,
    'pub const OPTS: &[Opt] = &[\n',
    '''pub const OPTS: &[Opt] = &[
    Opt {
        key: "ultra_performance",
        cat: "Performance",
        label: "Extreme performance",
        desc: "Removes the Android 60 FPS cap and requests the display's full refresh rate. Keeps the 3D resolution, textures, shadows and visual effects unchanged. Limits retained asset bytes in RAM to 96 MiB and returns freed allocator pages sooner. Actual FPS still depends on the scene, GPU load, temperature and display refresh rate.",
        env: "RUSTUDIO_ULTRA_PERFORMANCE",
        kind: OptKind::Bool,
    },
''',
)
replace_once(
    settings,
    '        key if o.cat == "Performance" => Shown::Choice(performance_choice(key)),',
    '''        key if o.cat == "Performance" && matches!(o.kind, OptKind::Choice(_)) => Shown::Choice(performance_choice(key)),
        "ultra_performance" => Shown::Bool(ultra_performance()),''',
)
replace_once(
    settings,
    '''    let OptKind::Choice(items) = o.kind else { return 0 };
    let value = env(o.env)''',
    '''    let OptKind::Choice(items) = o.kind else { return 0 };
    if key == "fps"
        && cfg!(target_os = "android")
        && ultra_performance()
        && env("RUSTUDIO_PERF_FPS").is_none()
    {
        return items.iter().position(|(id, _)| *id == "unlimited").unwrap_or(0);
    }
    let value = env(o.env)''',
)
replace_once(
    settings,
    '!matches!(key, "project_any_path" | "builtin_plugins")',
    '!matches!(key, "project_any_path" | "builtin_plugins" | "ultra_performance")',
)
replace_once(
    settings,
    'pub fn fps_limit() -> Option<f32> {\n',
    '''pub fn fps_limit() -> Option<f32> {
    // On Android, no editor-side cap lets the display run at its actual
    // supported refresh rate instead of the normal 60 FPS phone default.
    if cfg!(target_os = "android") && ultra_performance() && env("RUSTUDIO_PERF_FPS").is_none() {
        return None;
    }
''',
)
# Env > saved > off. False-like env values make it easy to disable in test runs.
replace_once(
    settings,
    'pub fn fps_limit() -> Option<f32> {',
    '''pub fn resolve_ultra_performance(env: Option<&str>, saved: Option<&Value>) -> bool {
    match env {
        Some(v) => {
            let v = v.trim();
            !(v.is_empty() || v == "0" || v.eq_ignore_ascii_case("false") || v.eq_ignore_ascii_case("off") || v.eq_ignore_ascii_case("no"))
        }
        None => saved.and_then(Value::as_bool).unwrap_or(false),
    }
}

pub fn ultra_performance() -> bool {
    resolve_ultra_performance(env("RUSTUDIO_ULTRA_PERFORMANCE").as_deref(), saved("ultra_performance").as_ref())
}

pub fn fps_limit() -> Option<f32> {''',
)
replace_once(
    settings,
    '    #[test]\n    fn restart_shows_only_while_a_restart_option_differs_from_startup() {',
    '''    #[test]
    fn ultra_performance_uses_env_then_saved_then_off() {
        assert!(!resolve_ultra_performance(None, None));
        assert!(resolve_ultra_performance(None, Some(&json!(true))));
        assert!(!resolve_ultra_performance(None, Some(&json!(false))));
        assert!(resolve_ultra_performance(Some("1"), Some(&json!(false))));
        assert!(!resolve_ultra_performance(Some("off"), Some(&json!(true))));
        assert!(!resolve_ultra_performance(Some("0"), None));
    }

    #[test]
    fn restart_shows_only_while_a_restart_option_differs_from_startup() {''',
)

# Bound the editor's retained in-memory copies of downloaded asset bytes.
# Uploaded GPU textures and scene visuals stay intact; an evicted byte blob is
# re-read from the already bounded on-disk asset cache if requested again.
assets = "crates/rustudio-core/src/assets.rs"
replace_once(
    assets,
    "use std::collections::{HashMap, HashSet};",
    "use std::collections::{HashMap, HashSet, VecDeque};",
)
replace_once(
    assets,
    "    memory: HashMap<AssetRef, Arc<Vec<u8>>>,",
    """    memory: HashMap<AssetRef, Arc<Vec<u8>>>,
    memory_order: VecDeque<AssetRef>,
    memory_bytes: usize,""",
)
replace_once(
    assets,
    "            memory: HashMap::new(),",
    """            memory: HashMap::new(),
            memory_order: VecDeque::new(),
            memory_bytes: 0,""",
)
replace_once(
    assets,
    "impl AssetStore {\n",
    """impl AssetStore {
    fn remember_memory(&mut self, asset: AssetRef, bytes: Arc<Vec<u8>>) {
        if let Some(old) = self.memory.insert(asset, bytes.clone()) {
            self.memory_bytes = self.memory_bytes.saturating_sub(old.len());
        } else {
            self.memory_order.push_back(asset);
        }
        self.memory_bytes = self.memory_bytes.saturating_add(bytes.len());
        self.trim_memory_cache();
    }

    fn trim_memory_cache(&mut self) {
        const ULTRA_CACHE_BYTES: usize = 96 * 1024 * 1024;
        let cap = if crate::rustudio_settings::ultra_performance() {
            ULTRA_CACHE_BYTES
        } else {
            usize::MAX
        };
        while self.memory_bytes > cap {
            let Some(oldest) = self.memory_order.pop_front() else {
                break;
            };
            if let Some(bytes) = self.memory.remove(&oldest) {
                self.memory_bytes = self.memory_bytes.saturating_sub(bytes.len());
            }
        }
    }

""",
)
replace_all(
    assets,
    "self.memory.insert(a, b.clone());",
    "self.remember_memory(a, b.clone());",
    2,
)
replace_once(
    assets,
    "                    self.memory.insert(a, bytes);",
    "                    self.remember_memory(a, bytes);",
)
replace_once(
    assets,
    "                        self.memory.insert(a, Arc::new(b));",
    "                        self.remember_memory(a, Arc::new(b));",
)
replace_once(
    assets,
    "    pub fn poll(&mut self) -> Vec<AssetRef> {\n",
    """    pub fn poll(&mut self) -> Vec<AssetRef> {
        self.trim_memory_cache();
""",
)

# After an asset/texture loading burst, return unused allocator pages sooner.
heap = "crates/rustudio-core/src/heap.rs"
replace_once(
    heap,
    "    let mut s = STATE.lock().unwrap_or_else(|e| e.into_inner());",
    """    let settle_after = if crate::rustudio_settings::ultra_performance() { 0.25 } else { 1.0 };
    let mut s = STATE.lock().unwrap_or_else(|e| e.into_inner());""",
)
replace_once(
    heap,
    "            Some(t) if t.elapsed().as_secs_f32() >= 1.0 => {",
    "            Some(t) if t.elapsed().as_secs_f32() >= settle_after => {",
)

print("Applied the single Ultra Performance option. No AI agent or other feature is added.")
