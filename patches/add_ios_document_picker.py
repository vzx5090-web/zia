#!/usr/bin/env python3
"""Add the native iOS Files picker bridge to the prepared Rustudio source."""
from pathlib import Path
import sys

if len(sys.argv) != 2:
    raise SystemExit("usage: add_ios_document_picker.py <rustudio-source-dir>")

root = Path(sys.argv[1]).resolve()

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
        raise SystemExit(f"{path}: expected one exact match, found {count}: {old[:120]!r}")
    write(path, value.replace(old, new, 1))

dialog = read("src/file_dialog.rs")

old_import = """#[cfg(all(not(target_os = "android"), not(target_os = "ios")))]
use std::sync::mpsc::{channel, Receiver, TryRecvError};"""
new_import = """#[cfg(any(target_os = "ios", all(not(target_os = "android"), not(target_os = "ios"))))]
use std::sync::mpsc::{channel, Receiver, TryRecvError};"""
if old_import not in dialog:
    raise SystemExit("src/file_dialog.rs: desktop channel import not found")
dialog = dialog.replace(old_import, new_import, 1)

old_struct = """    #[cfg(target_os = "android")]
    pending: Option<(Purpose, crate::android::storage::Picker, bool)>,
    /// Repainted when a dialog closes (the UI may be idle meanwhile)."""
new_struct = """    #[cfg(target_os = "android")]
    pending: Option<(Purpose, crate::android::storage::Picker, bool)>,
    /// iOS Files document picker result; the UIKit delegate completes it asynchronously.
    #[cfg(target_os = "ios")]
    pending: Option<(Purpose, Receiver<Vec<PathBuf>>, bool)>,
    /// Repainted when a dialog closes (the UI may be idle meanwhile)."""
if old_struct not in dialog:
    raise SystemExit("src/file_dialog.rs: Dialogs struct platform fields not found")
dialog = dialog.replace(old_struct, new_struct, 1)

old_busy = """        #[cfg(target_os = "ios")]
        {
            false
        }"""
new_busy = """        #[cfg(target_os = "ios")]
        {
            self.pending.is_some()
        }"""
if old_busy not in dialog:
    raise SystemExit("src/file_dialog.rs: iOS busy placeholder not found")
dialog = dialog.replace(old_busy, new_busy, 1)

old_stubs = """    /// iOS file picker bridge is installed by the native UIKit host.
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

"""
new_methods = """    /// Presents the native iOS Files picker; selected URLs are returned to the editor.
    #[cfg(target_os = "ios")]
    pub fn start(&mut self, purpose: Purpose, request: Request, kind: Kind) -> bool {
        if self.busy() {
            return false;
        }
        let rx = ios_picker::start(request, kind, false, self.ctx.clone());
        self.pending = Some((purpose, rx, false));
        true
    }

    #[cfg(target_os = "ios")]
    pub fn start_multi(&mut self, purpose: Purpose, request: Request) -> bool {
        if self.busy() {
            return false;
        }
        let rx = ios_picker::start(request, Kind::PickFile, true, self.ctx.clone());
        self.pending = Some((purpose, rx, true));
        true
    }

    #[cfg(target_os = "ios")]
    pub fn poll(&mut self) -> Option<(Purpose, Option<PathBuf>)> {
        let (_, rx, multi) = self.pending.as_ref()?;
        if *multi {
            return None;
        }
        let paths = match rx.try_recv() {
            Ok(paths) => paths,
            Err(TryRecvError::Empty) => return None,
            Err(TryRecvError::Disconnected) => Vec::new(),
        };
        self.pending.take().map(|(purpose, _, _)| (purpose, paths.into_iter().next()))
    }

    #[cfg(target_os = "ios")]
    pub fn poll_multi(&mut self) -> Option<(Purpose, Vec<PathBuf>)> {
        let (_, rx, multi) = self.pending.as_ref()?;
        if !*multi {
            return None;
        }
        let paths = match rx.try_recv() {
            Ok(paths) => paths,
            Err(TryRecvError::Empty) => return None,
            Err(TryRecvError::Disconnected) => Vec::new(),
        };
        self.pending.take().map(|(purpose, _, _)| (purpose, paths))
    }

"""
if old_stubs not in dialog:
    raise SystemExit("src/file_dialog.rs: iOS placeholder methods not found")
dialog = dialog.replace(old_stubs, new_methods, 1)

# The bridge uses a one-shot channel so the editor keeps its existing polling
# contract. UIKit presents the Files picker on the main queue and calls back
# with a JSON list of sandbox/security-scoped paths.
marker = """#[derive(Default)]
pub struct Dialogs {"""
bridge = r'''#[cfg(target_os = "ios")]
mod ios_picker {
    use super::{Kind, Request};
    use std::collections::HashMap;
    use std::ffi::{CStr, CString};
    use std::os::raw::c_char;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::sync::mpsc::{channel, Receiver, Sender};
    use std::sync::{Mutex, OnceLock};

    struct Pending {
        sender: Sender<Vec<PathBuf>>,
        ctx: Option<egui::Context>,
    }

    static NEXT_ID: AtomicU64 = AtomicU64::new(1);
    static PENDING: OnceLock<Mutex<HashMap<u64, Pending>>> = OnceLock::new();

    unsafe extern "C" {
        fn rustudio_ios_present_document_picker(
            request_id: u64,
            kind: u32,
            multiple: u8,
            title: *const c_char,
            file_name: *const c_char,
            extensions_json: *const c_char,
        );
    }

    fn c_string(value: &str) -> CString {
        CString::new(value.replace('\0', "")).expect("NUL bytes were removed")
    }

    pub fn start(
        request: Request,
        kind: Kind,
        multiple: bool,
        ctx: Option<egui::Context>,
    ) -> Receiver<Vec<PathBuf>> {
        let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        let (sender, receiver) = channel();
        let pending = PENDING.get_or_init(|| Mutex::new(HashMap::new()));
        if let Ok(mut map) = pending.lock() {
            map.insert(id, Pending { sender, ctx });
        } else {
            return receiver;
        }

        let native_kind = match kind {
            Kind::PickFile => 0,
            Kind::PickFolder => 1,
            Kind::SaveFile => 2,
        };
        let title = c_string(request.title.as_deref().unwrap_or("Choose a file"));
        let file_name = c_string(request.file_name.as_deref().unwrap_or(""));
        let extensions: Vec<String> = request
            .filters
            .into_iter()
            .flat_map(|(_, values)| values)
            .collect();
        let extensions_json = c_string(
            &serde_json::to_string(&extensions).unwrap_or_else(|_| "[]".to_owned()),
        );

        // SAFETY: the host copies every string before returning to this call.
        unsafe {
            rustudio_ios_present_document_picker(
                id,
                native_kind,
                u8::from(multiple),
                title.as_ptr(),
                file_name.as_ptr(),
                extensions_json.as_ptr(),
            );
        }
        receiver
    }

    /// Called by the UIKit document-picker delegate in the native host.
    #[unsafe(no_mangle)]
    pub extern "C" fn rustudio_ios_file_picker_complete(
        request_id: u64,
        paths_json: *const c_char,
        cancelled: u8,
    ) {
        let pending = PENDING
            .get()
            .and_then(|map| map.lock().ok())
            .and_then(|mut map| map.remove(&request_id));
        let Some(pending) = pending else {
            return;
        };

        let paths = if cancelled != 0 || paths_json.is_null() {
            Vec::new()
        } else {
            // SAFETY: the Objective-C host passes a NUL-terminated NSString UTF-8 buffer
            // and calls this function before releasing that string.
            let json = unsafe { CStr::from_ptr(paths_json) }.to_string_lossy();
            serde_json::from_str::<Vec<String>>(&json)
                .unwrap_or_default()
                .into_iter()
                .map(PathBuf::from)
                .collect()
        };
        let _ = pending.sender.send(paths);
        if let Some(ctx) = pending.ctx {
            ctx.request_repaint();
        }
    }
}

'''
if dialog.count(marker) != 1:
    raise SystemExit("src/file_dialog.rs: Dialogs declaration marker not found")
dialog = dialog.replace(marker, bridge + marker, 1)
write("src/file_dialog.rs", dialog)

# UIKit host: open file, folder, multi-file selection, and a save destination
# (a user-selected folder plus the requested filename). Folder URLs keep their
# security-scoped access alive for the lifetime of the app process.
write("ios/Sources/main.m", r'''#import <UIKit/UIKit.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <Foundation/Foundation.h>
#include <stdint.h>

extern void start_rustudio_ios(void);
extern void rustudio_ios_file_picker_complete(uint64_t request_id, const char *paths_json, uint8_t cancelled);

@interface RustudioDocumentPickerDelegate : NSObject <UIDocumentPickerDelegate>
@property(nonatomic, assign) uint64_t requestID;
@property(nonatomic, assign) uint32_t kind;
@property(nonatomic, copy) NSString *fileName;
@end

static NSMutableDictionary<NSNumber *, RustudioDocumentPickerDelegate *> *gPickers;
static NSMutableArray<NSURL *> *gSecurityScopedURLs;

@implementation RustudioDocumentPickerDelegate

- (void)completeWithPaths:(NSArray<NSString *> *)paths cancelled:(BOOL)cancelled {
    NSError *error = nil;
    NSData *data = [NSJSONSerialization dataWithJSONObject:paths options:0 error:&error];
    NSString *json = data ? [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] : @"[]";
    rustudio_ios_file_picker_complete(self.requestID, json.UTF8String, cancelled ? 1 : 0);
    [gPickers removeObjectForKey:@(self.requestID)];
}

- (void)documentPicker:(UIDocumentPickerViewController *)controller didPickDocumentsAtURLs:(NSArray<NSURL *> *)urls {
    NSMutableArray<NSString *> *paths = [NSMutableArray array];
    for (NSURL *url in urls) {
        if (self.kind == 1 || self.kind == 2) {
            if ([url startAccessingSecurityScopedResource]) {
                @synchronized (gSecurityScopedURLs) {
                    [gSecurityScopedURLs addObject:url];
                }
            }
            if (self.kind == 2) {
                NSString *name = self.fileName.lastPathComponent;
                if (name.length == 0) name = @"Untitled.rbxl";
                url = [url URLByAppendingPathComponent:name isDirectory:NO];
            }
        }
        [paths addObject:url.path ?: @""];
    }
    [self completeWithPaths:paths cancelled:NO];
}

- (void)documentPickerWasCancelled:(UIDocumentPickerViewController *)controller {
    [self completeWithPaths:@[] cancelled:YES];
}

@end

static UIViewController *RustudioTopViewController(void) {
    UIApplication *app = UIApplication.sharedApplication;
    UIWindow *keyWindow = nil;
    for (UIScene *scene in app.connectedScenes) {
        if (![scene isKindOfClass:[UIWindowScene class]]) continue;
        UIWindowScene *windowScene = (UIWindowScene *)scene;
        for (UIWindow *window in windowScene.windows) {
            if (window.isKeyWindow) {
                keyWindow = window;
                break;
            }
        }
        if (keyWindow) break;
    }
    if (!keyWindow) {
        for (UIScene *scene in app.connectedScenes) {
            if (![scene isKindOfClass:[UIWindowScene class]]) continue;
            UIWindowScene *windowScene = (UIWindowScene *)scene;
            if (windowScene.windows.count) {
                keyWindow = windowScene.windows.firstObject;
                break;
            }
        }
    }
    UIViewController *controller = keyWindow.rootViewController;
    while (controller.presentedViewController) {
        controller = controller.presentedViewController;
    }
    return controller;
}

void rustudio_ios_present_document_picker(
    uint64_t request_id,
    uint32_t kind,
    uint8_t multiple,
    const char *title_c,
    const char *file_name_c,
    const char *extensions_json_c
) {
    NSString *title = title_c ? [NSString stringWithUTF8String:title_c] : @"Choose a file";
    NSString *fileName = file_name_c ? [NSString stringWithUTF8String:file_name_c] : @"";
    NSString *extensionsJSON = extensions_json_c ? [NSString stringWithUTF8String:extensions_json_c] : @"[]";

    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *presenter = RustudioTopViewController();
        if (!presenter) {
            const char *empty = "[]";
            rustudio_ios_file_picker_complete(request_id, empty, 1);
            return;
        }

        NSMutableArray<UTType *> *types = [NSMutableArray array];
        if (kind == 1 || kind == 2) {
            [types addObject:UTType.folder];
        } else {
            NSError *jsonError = nil;
            id parsed = [NSJSONSerialization JSONObjectWithData:[extensionsJSON dataUsingEncoding:NSUTF8StringEncoding]
                                                        options:0 error:&jsonError];
            if ([parsed isKindOfClass:[NSArray class]]) {
                for (id value in (NSArray *)parsed) {
                    if (![value isKindOfClass:[NSString class]]) continue;
                    UTType *type = [UTType typeWithFilenameExtension:(NSString *)value];
                    if (type) [types addObject:type];
                }
            }
            if (types.count == 0) [types addObject:UTType.item];
        }

        UIDocumentPickerViewController *picker =
            [[UIDocumentPickerViewController alloc] initForOpeningContentTypes:types
                                                                         asCopy:(kind == 0)];
        picker.allowsMultipleSelection = (multiple != 0);
        picker.title = title.length ? title : (kind == 2 ? @"Choose save folder" : @"Choose file");

        RustudioDocumentPickerDelegate *delegate = [RustudioDocumentPickerDelegate new];
        delegate.requestID = request_id;
        delegate.kind = kind;
        delegate.fileName = fileName;
        picker.delegate = delegate;
        picker.modalPresentationStyle = UIModalPresentationFormSheet;

        if (!gPickers) gPickers = [NSMutableDictionary dictionary];
        if (!gSecurityScopedURLs) gSecurityScopedURLs = [NSMutableArray array];
        gPickers[@(request_id)] = delegate;
        [presenter presentViewController:picker animated:YES completion:nil];
    });
}

int main(int argc, char *argv[]) {
    @autoreleasepool {
        start_rustudio_ios();
    }
    return 0;
}
''')

print("Native iOS Files picker bridge added.")
