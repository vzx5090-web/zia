//! Embedded AI agent for Rustudio Android. It calls the built-in MCP server,
//! so the model operates on the live Studio document rather than generating
//! disconnected scripts.

use std::any::Any;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::Arc;
use std::time::Duration;

use egui::{RichText, TextEdit};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::plugin_host::native::{
    NativeHostCtx, NativePlugin, NativePluginEntry, NativePluginMeta, NativePluginRequest,
    NativeWidgetSpec,
};

pub const ID: &str = "rustudio_RustudioAIAgent";
const MCP_URL: &str = "http://127.0.0.1:44755/mcp";
const MAX_TURNS: usize = 12;
const MAX_TOOL_RESULT_CHARS: usize = 14_000;

#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
struct AgentConfig {
    provider: String,
    endpoint: String,
    model: String,
    api_key: String,
    remember_api_key: bool,
    system_prompt: String,
}

impl Default for AgentConfig {
    fn default() -> Self {
        Self {
            provider: "OpenAI".into(),
            endpoint: endpoint_for("OpenAI").into(),
            model: "gpt-4.1-mini".into(),
            api_key: String::new(),
            remember_api_key: false,
            system_prompt: "You are the built-in AI agent inside Rustudio, a mobile Roblox Studio editor. You can inspect and operate the currently open project through the supplied Rustudio tools. Work directly on the live project: inspect before editing, build complete scenes and systems when asked, verify changes with the available tools, read Output after running tests, and fix errors instead of merely describing code. Use the editor tools for workspace objects, scripts, properties, playtesting, files, and plugins. Do not claim an action succeeded unless its tool result confirms it. Keep changes scoped to the user's request. The live Team Create write group is disabled by the host for safety; never claim to have changed a live collaboration session.".into(),
        }
    }
}

fn endpoint_for(provider: &str) -> &'static str {
    match provider {
        "Gemini" => "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "Groq" => "https://api.groq.com/openai/v1/chat/completions",
        "DeepSeek" => "https://api.deepseek.com/chat/completions",
        "OpenRouter" => "https://openrouter.ai/api/v1/chat/completions",
        "Mistral" => "https://api.mistral.ai/v1/chat/completions",
        "Custom" => "",
        _ => "https://api.openai.com/v1/chat/completions",
    }
}

fn model_for(provider: &str) -> &'static str {
    match provider {
        "Gemini" => "gemini-2.5-flash",
        "Groq" => "llama-3.3-70b-versatile",
        "DeepSeek" => "deepseek-chat",
        "OpenRouter" => "openai/gpt-4.1-mini",
        "Mistral" => "mistral-small-latest",
        "Custom" => "",
        _ => "gpt-4.1-mini",
    }
}

fn config_path() -> PathBuf {
    rustudio_core::paths::config()
        .join("rustudio")
        .join("ai-agent.json")
}

impl AgentConfig {
    fn load() -> Self {
        let mut value = std::fs::read_to_string(config_path())
            .ok()
            .and_then(|s| serde_json::from_str::<AgentConfig>(&s).ok())
            .unwrap_or_default();
        if !value.remember_api_key {
            value.api_key.clear();
        }
        value
    }

    fn save(&self) -> Result<(), String> {
        let path = config_path();
        let parent = path.parent().ok_or("AI settings path has no parent")?;
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        let mut stored = self.clone();
        if !stored.remember_api_key {
            stored.api_key.clear();
        }
        let bytes = serde_json::to_vec_pretty(&stored).map_err(|e| e.to_string())?;
        let tmp = path.with_extension("json.tmp");
        std::fs::write(&tmp, bytes).map_err(|e| e.to_string())?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600));
        }
        std::fs::rename(&tmp, &path).map_err(|e| e.to_string())
    }
}

enum AgentEvent {
    Status(String),
    Complete { history: Vec<Value>, answer: String },
    Failed(String),
}

pub struct RustudioAIAgent {
    config: AgentConfig,
    prompt: String,
    chat: Vec<(String, String)>,
    history: Vec<Value>,
    status: String,
    busy: bool,
    auto_open_requested: bool,
    rx: Option<Receiver<AgentEvent>>,
    cancel: Option<Arc<AtomicBool>>,
    save_message: String,
}

impl Default for RustudioAIAgent {
    fn default() -> Self {
        Self {
            config: AgentConfig::load(),
            prompt: String::new(),
            chat: Vec::new(),
            history: Vec::new(),
            status: "Ready".into(),
            busy: false,
            auto_open_requested: false,
            rx: None,
            cancel: None,
            save_message: String::new(),
        }
    }
}

impl RustudioAIAgent {
    fn start_turn(&mut self) {
        let user = self.prompt.trim().to_string();
        if user.is_empty() || self.config.api_key.trim().is_empty() || self.busy {
            return;
        }
        let endpoint = self.config.endpoint.trim().to_string();
        let model = self.config.model.trim().to_string();
        let api_key = self.config.api_key.clone();
        let system_prompt = self.config.system_prompt.clone();
        let history = self.history.clone();

        self.chat.push(("You".into(), user.clone()));
        self.prompt.clear();
        self.busy = true;
        self.status = "Connecting to AI and Rustudio…".into();

        let (tx, rx) = mpsc::channel();
        let cancel = Arc::new(AtomicBool::new(false));
        self.cancel = Some(cancel.clone());
        self.rx = Some(rx);

        let spawn = std::thread::Builder::new()
            .name("rustudio-ai-agent".into())
            .spawn(move || run_agent(endpoint, model, api_key, system_prompt, history, user, tx, cancel));
        if let Err(e) = spawn {
            self.busy = false;
            self.status = format!("Could not start agent: {e}");
        }
    }

    fn poll_worker(&mut self) {
        let mut disconnected = false;
        if let Some(rx) = &self.rx {
            loop {
                match rx.try_recv() {
                    Ok(AgentEvent::Status(s)) => self.status = s,
                    Ok(AgentEvent::Complete { history, answer }) => {
                        self.history = history;
                        if !answer.trim().is_empty() {
                            self.chat.push(("AI".into(), answer));
                        }
                        self.status = "Ready".into();
                        self.busy = false;
                        self.cancel = None;
                    }
                    Ok(AgentEvent::Failed(e)) => {
                        self.chat.push(("Error".into(), e.clone()));
                        self.status = "Request failed".into();
                        self.busy = false;
                        self.cancel = None;
                    }
                    Err(mpsc::TryRecvError::Empty) => break,
                    Err(mpsc::TryRecvError::Disconnected) => {
                        disconnected = true;
                        break;
                    }
                }
            }
        }
        if disconnected {
            self.rx = None;
            if self.busy {
                self.busy = false;
                self.status = "Agent worker stopped".into();
            }
        }
    }

    fn render_settings(&mut self, ui: &mut egui::Ui) {
        ui.horizontal_wrapped(|ui| {
            egui::ComboBox::from_id_salt("rustudio_ai_provider")
                .selected_text(&self.config.provider)
                .show_ui(ui, |ui| {
                    for provider in ["OpenAI", "Gemini", "Groq", "DeepSeek", "OpenRouter", "Mistral", "Custom"] {
                        if ui.selectable_label(self.config.provider == provider, provider).clicked() {
                            self.config.provider = provider.into();
                            self.config.endpoint = endpoint_for(provider).into();
                            self.config.model = model_for(provider).into();
                        }
                    }
                });
            if ui.button("Save settings").clicked() {
                self.save_message = match self.config.save() {
                    Ok(()) => "Saved in private app storage".into(),
                    Err(e) => format!("Save failed: {e}"),
                };
            }
        });
        ui.label(RichText::new("Model").small().color(egui::Color32::GRAY));
        ui.add(TextEdit::singleline(&mut self.config.model).hint_text("Model id"));
        ui.label(RichText::new("API endpoint").small().color(egui::Color32::GRAY));
        ui.add(TextEdit::singleline(&mut self.config.endpoint).hint_text("OpenAI-compatible /chat/completions URL"));
        ui.label(RichText::new("API key").small().color(egui::Color32::GRAY));
        ui.add(TextEdit::singleline(&mut self.config.api_key).password(true).hint_text("Paste your provider API key"));
        ui.checkbox(&mut self.config.remember_api_key, "Remember API key in private app storage");
        egui::CollapsingHeader::new("System prompt")
            .default_open(false)
            .show(ui, |ui| {
                ui.add_sized(
                    [ui.available_width(), 110.0],
                    TextEdit::multiline(&mut self.config.system_prompt).desired_rows(5),
                );
            });
        if !self.save_message.is_empty() {
            ui.label(RichText::new(&self.save_message).small().color(egui::Color32::LIGHT_BLUE));
        }
    }

    fn render_chat(&mut self, ui: &mut egui::Ui) {
        egui::ScrollArea::vertical()
            .id_salt("rustudio_ai_chat")
            .auto_shrink([false, false])
            .stick_to_bottom(true)
            .max_height(ui.available_height().max(100.0))
            .show(ui, |ui| {
                for (role, message) in &self.chat {
                    ui.group(|ui| {
                        ui.label(RichText::new(role).strong());
                        ui.add(
                            LabelWrap::new(message),
                        );
                    });
                }
            });

        ui.separator();
        ui.add_sized(
            [ui.available_width(), 76.0],
            TextEdit::multiline(&mut self.prompt)
                .desired_rows(3)
                .hint_text("Tell the AI what to build, edit, test, or fix…"),
        );
        ui.horizontal(|ui| {
            if self.busy {
                if ui.button("Stop").clicked() {
                    if let Some(cancel) = &self.cancel {
                        cancel.store(true, Ordering::Relaxed);
                    }
                    self.status = "Stopping…".into();
                }
            } else {
                let enabled = !self.config.api_key.trim().is_empty() && !self.prompt.trim().is_empty();
                if ui.add_enabled(enabled, egui::Button::new("Send to AI")).clicked() {
                    let _ = self.config.save();
                    self.start_turn();
                }
            }
            if ui.button("Clear chat").clicked() && !self.busy {
                self.chat.clear();
                self.history.clear();
            }
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                ui.label(RichText::new(&self.status).small().color(egui::Color32::GRAY));
            });
        });
    }
}

struct LabelWrap<'a>(&'a str);

impl<'a> LabelWrap<'a> {
    fn new(s: &'a str) -> Self {
        Self(s)
    }
}

impl<'a> egui::Widget for LabelWrap<'a> {
    fn ui(self, ui: &mut egui::Ui) -> egui::Response {
        ui.add(egui::Label::new(self.0).wrap())
    }
}

impl NativePlugin for RustudioAIAgent {
    fn meta(&self) -> NativePluginMeta {
        NativePluginMeta {
            id: ID,
            display_name: "AI Agent",
            description: "Talk to an AI provider and let it operate the live Studio project through native editor tools",
            builtin_tool: None,
            capability: Some("ai_agent"),
            widget: Some(NativeWidgetSpec {
                id: "ai_agent",
                title: "AI Agent",
                placement_key: None,
                dock_state: "Right",
                float_size: [430.0, 700.0],
            }),
            has_bottom_bar: true,
        }
    }

    fn as_any(&self) -> &dyn Any {
        self
    }

    fn as_any_mut(&mut self) -> &mut dyn Any {
        self
    }

    fn on_load(&mut self) {
        self.config = AgentConfig::load();
    }

    fn on_unload(&mut self, _ctx: &mut NativeHostCtx<'_>) {
        if let Some(cancel) = &self.cancel {
            cancel.store(true, Ordering::Relaxed);
        }
    }

    fn tick(&mut self, ctx: &mut NativeHostCtx<'_>, _widget_open: bool) {
        if ctx.interactive && !self.auto_open_requested {
            self.auto_open_requested = true;
            ctx.requests.push(NativePluginRequest::SetWidgetOpen(true));
        }
        self.poll_worker();
    }

    fn render_widget(&mut self, ui: &mut egui::Ui, _ctx: &mut NativeHostCtx<'_>) {
        ui.vertical(|ui| {
            ui.horizontal(|ui| {
                ui.heading("Rustudio AI Agent");
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.label(RichText::new("Project control").small().color(egui::Color32::LIGHT_BLUE));
                });
            });
            ui.separator();
            self.render_settings(ui);
            ui.separator();
            self.render_chat(ui);
        });
    }

    fn render_bottom_bar(&mut self, ui: &mut egui::Ui, ctx: &mut NativeHostCtx<'_>) {
        ui.horizontal(|ui| {
            if ui.small_button("✦ AI Agent").on_hover_text("Open the built-in AI agent").clicked() {
                ctx.requests.push(NativePluginRequest::SetWidgetOpen(true));
            }
            ui.label(RichText::new("AI can inspect, edit, and test the current place").small().color(egui::Color32::GRAY));
        });
    }
}

pub fn plugin_entry() -> NativePluginEntry {
    NativePluginEntry {
        meta: RustudioAIAgent::default().meta(),
        factory: Box::new(|| Box::new(RustudioAIAgent::default())),
    }
}

fn run_agent(
    endpoint: String,
    model: String,
    api_key: String,
    system_prompt: String,
    history: Vec<Value>,
    user: String,
    tx: Sender<AgentEvent>,
    cancel: Arc<AtomicBool>,
) {
    let agent = rustudio_account::http::agent(
        ureq::Agent::config_builder()
            .timeout_global(Some(Duration::from_secs(120)))
            .timeout_connect(Some(Duration::from_secs(20)))
            .http_status_as_error(false)
            .user_agent("Rustudio-AI-Agent/1.0")
            .build(),
    );

    let _ = tx.send(AgentEvent::Status("Connecting to Rustudio tools…".into()));
    let mut tools = None;
    for _ in 0..10 {
        if cancel.load(Ordering::Relaxed) {
            return;
        }
        match mcp_request(&agent, "tools/list", json!({})) {
            Ok(result) => {
                tools = result.get("tools").and_then(Value::as_array).cloned();
                if tools.is_some() {
                    break;
                }
            }
            Err(_) => std::thread::sleep(Duration::from_millis(350)),
        }
    }
    let Some(tools) = tools else {
        let _ = tx.send(AgentEvent::Failed("Rustudio's local tool server did not start. Close and reopen the project, then retry.".into()));
        return;
    };

    let tool_defs: Vec<Value> = tools.iter().filter_map(|t| {
        let name = t.get("name")?.as_str()?;
        let description = t.get("description").and_then(Value::as_str).unwrap_or("");
        let parameters = t.get("inputSchema").cloned().unwrap_or_else(|| json!({
            "type": "object",
            "properties": {}
        }));
        Some(json!({
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters
            }
        }))
    }).collect();

    let mut messages = vec![json!({"role":"system","content":system_prompt})];
    messages.extend(history);
    messages.push(json!({"role":"user","content":user}));

    for turn in 0..MAX_TURNS {
        if cancel.load(Ordering::Relaxed) {
            let _ = tx.send(AgentEvent::Failed("Stopped by user.".into()));
            return;
        }
        let _ = tx.send(AgentEvent::Status(format!("Thinking… step {}/{}", turn + 1, MAX_TURNS)));
        let mut request = json!({
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "stream": false
        });
        if !tool_defs.is_empty() {
            request["tools"] = Value::Array(tool_defs.clone());
            request["tool_choice"] = json!("auto");
        }

        let response = match post_json(
            &agent,
            &endpoint,
            &request,
            &[("Authorization", &format!("Bearer {}", api_key))],
        ) {
            Ok(v) => v,
            Err(e) => {
                let _ = tx.send(AgentEvent::Failed(format!("AI API: {e}")));
                return;
            }
        };

        let Some(message) = response.pointer("/choices/0/message").cloned() else {
            let _ = tx.send(AgentEvent::Failed(format!("AI provider returned an unexpected response: {}", response)));
            return;
        };
        let tool_calls = message.get("tool_calls").and_then(Value::as_array).cloned().unwrap_or_default();
        if tool_calls.is_empty() {
            let answer = message.get("content").and_then(Value::as_str).unwrap_or("").to_string();
            messages.push(message);
            let saved_history = messages.into_iter().skip(1).collect();
            let _ = tx.send(AgentEvent::Complete { history: saved_history, answer });
            return;
        }

        messages.push(message);
        for call in tool_calls {
            if cancel.load(Ordering::Relaxed) {
                let _ = tx.send(AgentEvent::Failed("Stopped by user.".into()));
                return;
            }
            let call_id = call.get("id").and_then(Value::as_str).unwrap_or("tool_call").to_string();
            let function = call.get("function").cloned().unwrap_or(Value::Null);
            let name = function.get("name").and_then(Value::as_str).unwrap_or("").to_string();
            let raw_args = function.get("arguments").and_then(Value::as_str).unwrap_or("{}");
            let arguments: Value = match serde_json::from_str(raw_args) {
                Ok(v) => v,
                Err(e) => {
                    messages.push(json!({
                        "role":"tool",
                        "tool_call_id":call_id,
                        "content":format!("Invalid tool arguments: {e}")
                    }));
                    continue;
                }
            };
            let _ = tx.send(AgentEvent::Status(format!("Using editor tool: {name}")));
            let result = match mcp_request(&agent, "tools/call", json!({
                "name": name,
                "arguments": arguments
            })) {
                Ok(value) => {
                    let content = value.get("content").and_then(Value::as_array);
                    let mut pieces = Vec::new();
                    if let Some(items) = content {
                        for item in items {
                            if let Some(s) = item.get("text").and_then(Value::as_str) {
                                pieces.push(s.to_string());
                            } else if item.get("type").and_then(Value::as_str) == Some("image") {
                                pieces.push("[Tool returned an image; use screenshot descriptions or other inspection tools for details.]".into());
                            }
                        }
                    }
                    let mut text = pieces.join("\n");
                    if value.get("isError").and_then(Value::as_bool) == Some(true) {
                        text = format!("Tool error: {text}");
                    }
                    if text.chars().count() > MAX_TOOL_RESULT_CHARS {
                        text = text.chars().take(MAX_TOOL_RESULT_CHARS).collect::<String>() + "\n[Tool result truncated]";
                    }
                    text
                }
                Err(e) => format!("Tool transport error: {e}"),
            };
            messages.push(json!({
                "role":"tool",
                "tool_call_id":call_id,
                "content":result
            }));
        }
    }

    let _ = tx.send(AgentEvent::Failed(format!(
        "Reached the {MAX_TURNS}-step action limit. Ask me to continue from the current project state."
    )));
}

fn mcp_request(agent: &ureq::Agent, method: &str, params: Value) -> Result<Value, String> {
    let request = json!({
        "jsonrpc":"2.0",
        "id":1,
        "method":method,
        "params":params
    });
    // Reuse the token generated by the editor's own MCP settings. The server
    // remains localhost-only and authenticated; no unauthenticated control
    // endpoint is exposed to other apps on the device.
    let token = crate::mcp::settings::McpSettings::load(
        crate::mcp::settings::path().as_deref()
    ).token;
    let authorization = format!("Bearer {token}");
    let response = post_json(agent, MCP_URL, &request, &[("Authorization", authorization.as_str())])?;
    if let Some(error) = response.get("error") {
        return Err(error.to_string());
    }
    response.get("result").cloned().ok_or_else(|| "MCP response has no result".into())
}

fn post_json(
    agent: &ureq::Agent,
    url: &str,
    body: &Value,
    headers: &[(&str, &str)],
) -> Result<Value, String> {
    let bytes = serde_json::to_vec(body).map_err(|e| e.to_string())?;
    let mut builder = ureq::http::Request::builder()
        .method("POST")
        .uri(url)
        .header("Content-Type", "application/json");
    for (name, value) in headers {
        builder = builder.header(*name, *value);
    }
    let request = builder.body(bytes).map_err(|e| e.to_string())?;
    let mut response = agent.run(request).map_err(|e| e.to_string())?;
    let status = response.status().as_u16();
    let body = response
        .body_mut()
        .with_config()
        .limit(8 << 20)
        .read_to_vec()
        .map_err(|e| e.to_string())?;
    if !(200..300).contains(&status) {
        return Err(format!("HTTP {status}: {}", String::from_utf8_lossy(&body)));
    }
    serde_json::from_slice(&body).map_err(|e| format!("Invalid JSON response: {e}"))
}
