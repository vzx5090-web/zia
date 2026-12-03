#!/usr/bin/env python3
"""Prepare the existing Rustudio Android source tree for an iOS host build."""
from pathlib import Path

if len(__import__("sys").argv) != 2:
    raise SystemExit("usage: prepare_ios.py <rustudio-source-dir>")

root = Path(__import__("sys").argv[1]).resolve()

def read(path):
    p = root / path
    if not p.is_file():
        raise SystemExit(f"missing source file: {p}")
    return p.read_text(encoding="utf-8")

def write(path, value):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(value, encoding="utf-8")

def replace_once(path, old, new):
    value = read(path)
    count = value.count(old)
    if count != 1:
        raise SystemExit(f"{path}: expected exactly one match, got {count}: {old[:100]!r}")
    write(path, value.replace(old, new, 1))

# Keep the renderer and editor shared, but don't enable desktop display backends
# (Wayland/X11) on iOS. Linux receives those features through its own target.
cargo = read("Cargo.toml")
cargo = cargo.replace(
    '"crates/rustudio-android"]',
    '"crates/rustudio-android", "crates/rustudio-ios"]',
    1,
)
old_eframe = 'eframe = { version = "0.36", default-features = false, features = ["wgpu", "wayland", "x11", "default_fonts", "links"] }'
new_eframe = 'eframe = { version = "0.36", default-features = false, features = ["wgpu", "default_fonts", "links"] }'
if cargo.count(old_eframe) != 1:
    raise SystemExit("Cargo.toml: expected one common eframe dependency")
cargo = cargo.replace(old_eframe, new_eframe, 1)
linux_section = """[target.'cfg(target_os = "linux")'.dependencies]
eframe = { version = "0.36", default-features = false, features = ["wayland", "x11"] }

"""
marker = '[target.\'cfg(not(target_os = "android"))\'.dependencies]\n'
if cargo.count(marker) != 1:
    raise SystemExit("Cargo.toml: could not locate the desktop-only dependency section")
cargo = cargo.replace(marker, linux_section + '[target.\'cfg(all(not(target_os = "android"), not(target_os = "ios")))\'.dependencies]\n', 1)
write("Cargo.toml", cargo)

# rfd supports desktop backends, not UIKit. The iOS host supplies a document
# picker bridge; keep this first compile probe isolated from the desktop crate.
dialog = read("src/file_dialog.rs")
dialog = dialog.replace(
    '#[cfg(not(target_os = "android"))]',
    '#[cfg(all(not(target_os = "android"), not(target_os = "ios")))]',
)
# iOS methods are deliberately explicit until the native Files picker bridge
# is linked in: no rfd dependency is compiled for iOS.
needle = """        #[cfg(target_os = "android")]
        {
            self.pending.is_some()
        }"""
replacement = """        #[cfg(target_os = "ios")]
        {
            false
        }
        #[cfg(target_os = "android")]
        {
            self.pending.is_some()
        }"""
if dialog.count(needle) != 1:
    raise SystemExit("src/file_dialog.rs: busy() Android branch not found")
dialog = dialog.replace(needle, replacement, 1)

insert_before = """    /// Opens rustudio's own picker; false while another is open.
    #[cfg(target_os = "android")]"""
ios_methods = """    /// iOS file picker bridge is installed by the native UIKit host.
    #[cfg(target_os = "ios")]
    pub fn start(&mut self, _purpose: Purpose, _request: Request, _kind: Kind) -> bool {
        false
    }

    #[cfg(target_os = "ios")]
    pub fn start_multi(&mut self, _purpose: Purpose, _request: Request) -> bool {
        false
    }

    #[cfg(target_os = "ios")]
    pub fn poll(&mut self) -> Option<(Purpose, Option<PathBuf>)> {
        None
    }

    #[cfg(target_os = "ios")]
    pub fn poll_multi(&mut self) -> Option<(Purpose, Vec<PathBuf>)> {
        None
    }

""" + insert_before
if dialog.count(insert_before) != 1:
    raise SystemExit("src/file_dialog.rs: Android picker method marker not found")
dialog = dialog.replace(insert_before, ios_methods, 1)
write("src/file_dialog.rs", dialog)

# A tiny static-library entry point for Winit. Winit owns UIApplicationMain;
# Xcode's main.m calls this exported function, as documented by Winit.
write("crates/rustudio-ios/Cargo.toml", """[package]
name = "rustudio-ios"
version.workspace = true
edition.workspace = true
license.workspace = true
publish = false

[lib]
name = "rustudio_ios"
crate-type = ["staticlib"]
doctest = false

[dependencies]
rustudio = { path = "../.." }
rustudio-core = { path = "../rustudio-core" }
log = "0.4"
""")

write("crates/rustudio-ios/src/lib.rs", """//! iOS host entry point for the shared Rustudio editor.
#![deny(unsafe_op_in_unsafe_fn)]

#[global_allocator]
static ALLOC: rustudio_core::profiler::alloc::CountingAlloc =
    rustudio_core::profiler::alloc::CountingAlloc;

/// Called by the UIKit application's Objective-C main function.
/// Winit registers its application handler and starts UIApplicationMain.
#[unsafe(no_mangle)]
pub extern "C" fn start_rustudio_ios() {
    rustudio_core::profiler::alloc::CountingAlloc::mark_installed();
    rustudio_core::profiler::set_build(option_env!("RUSTUDIO_GIT_SHA").unwrap_or(""));
    if let Err(error) = rustudio::run() {
        log::error!("Rustudio iOS startup failed: {error}");
    }
}
""")

# UIKit bootstrap. Winit calls UIApplicationMain from run_app(), so this
# process entry point must not start a second UIApplicationMain itself.
write("ios/Sources/main.m", """#import <UIKit/UIKit.h>

extern void start_rustudio_ios(void);

int main(int argc, char *argv[]) {
    @autoreleasepool {
        start_rustudio_ios();
    }
    return 0;
}
""")


# Reuse the original high-resolution Rustudio icon as the native iOS app icon.
icon_source = root / "assets/icons/rustudio-1024.png"
if not icon_source.is_file():
    raise SystemExit(f"missing original Rustudio app icon: {icon_source}")
icon_dir = root / "ios/Assets.xcassets/AppIcon.appiconset"
icon_dir.mkdir(parents=True, exist_ok=True)
shutil.copy2(icon_source, icon_dir / "AppIcon.png")
write("ios/Assets.xcassets/AppIcon.appiconset/Contents.json", """{
  "images": [
    {
      "filename": "AppIcon.png",
      "idiom": "universal",
      "platform": "ios",
      "size": "1024x1024"
    }
  ],
  "info": {
    "author": "xcode",
    "version": 1
  }
}
""")

write("ios/Info.plist", """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>Rustudio</string>
    <key>CFBundleExecutable</key>
    <string>$(EXECUTABLE_NAME)</string>
    <key>CFBundleIdentifier</key>
    <string>$(PRODUCT_BUNDLE_IDENTIFIER)</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Rustudio</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSRequiresIPhoneOS</key>
    <true/>
    <key>MinimumOSVersion</key>
    <string>15.0</string>
    <key>UIApplicationSupportsIndirectInputEvents</key>
    <true/>
    <key>CADisableMinimumFrameDurationOnPhone</key>
    <true/>
    <key>UIFileSharingEnabled</key>
    <true/>
    <key>LSSupportsOpeningDocumentsInPlace</key>
    <true/>
    <key>UISupportedInterfaceOrientations</key>
    <array>
        <string>UIInterfaceOrientationPortrait</string>
        <string>UIInterfaceOrientationLandscapeLeft</string>
        <string>UIInterfaceOrientationLandscapeRight</string>
    </array>
    <key>UISupportedInterfaceOrientations~ipad</key>
    <array>
        <string>UIInterfaceOrientationPortrait</string>
        <string>UIInterfaceOrientationPortraitUpsideDown</string>
        <string>UIInterfaceOrientationLandscapeLeft</string>
        <string>UIInterfaceOrientationLandscapeRight</string>
    </array>
</dict>
</plist>
""")

write("ios/project.yml", """name: Rustudio
options:
  bundleIdPrefix: dev.rustudio
  deploymentTarget:
    iOS: "15.0"
targets:
  Rustudio:
    type: application
    platform: iOS
    deploymentTarget: "15.0"
    sources:
      - path: Sources
      - path: Assets.xcassets
      - path: ../api-dump.json
        buildPhase: resources
    settings:
      base:
        PRODUCT_BUNDLE_IDENTIFIER: dev.rustudio.studio
        PRODUCT_NAME: Rustudio
        ASSETCATALOG_COMPILER_APPICON_NAME: AppIcon
        INFOPLIST_FILE: Info.plist
        GENERATE_INFOPLIST_FILE: NO
        TARGETED_DEVICE_FAMILY: "1,2"
        IPHONEOS_DEPLOYMENT_TARGET: "15.0"
        ARCHS: arm64
        VALID_ARCHS: arm64
        CODE_SIGNING_ALLOWED: NO
        ENABLE_BITCODE: NO
        CLANG_ENABLE_MODULES: YES
        LIBRARY_SEARCH_PATHS:
          - "$(inherited)"
          - "$(PROJECT_DIR)/../target/aarch64-apple-ios/release"
        OTHER_LDFLAGS:
          - "$(inherited)"
          - "-lrustudio_ios"
          - "-lc++"
          - "-ObjC"
          - "-framework"
          - "UIKit"
          - "-framework"
          - "Foundation"
          - "-framework"
          - "Metal"
          - "-framework"
          - "MetalKit"
          - "-framework"
          - "QuartzCore"
          - "-framework"
          - "CoreGraphics"
          - "-framework"
          - "CoreText"
          - "-framework"
          - "CoreAudio"
          - "-framework"
          - "AudioToolbox"
          - "-framework"
          - "AVFoundation"
          - "-framework"
          - "Security"
          - "-framework"
          - "SystemConfiguration"
          - "-framework"
          - "UniformTypeIdentifiers"
          - "-framework"
          - "CoreMotion"
          - "-framework"
          - "CoreVideo"
          - "-framework"
          - "CFNetwork"
          - "-framework"
          - "Accelerate"
          - "-framework"
          - "GameController"
""")

print("iOS host and initial target adaptations prepared.")
