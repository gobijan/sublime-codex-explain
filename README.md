# Codex Explain for Sublime Text

Small Sublime Text package that explains the selected code with the local Codex CLI.

![Codex Explain showing a Sublime Text split with code on the left and the generated explanation on the right](assets/codex-explain-demo.png)

## What it does

- Adds `Codex: Explain Selection` to the Command Palette, context menu, and Tools menu.
- Sends the selected code, nearby context, file path, syntax, and project root to `codex exec`.
- Shows the answer in a stable rendered minihtml sheet by default, with optional popup, inline phantom, or output panel modes.
- Shows relevant documentation links based on the syntax, file path, selection, and nearby context.
- Lets you ask follow-up questions about the last explanation for the active view.
- Runs Codex in a background thread with read-only sandboxing, `--ask-for-approval never`, and `--ephemeral`.
- Falls back to the current line when there is no explicit selection.

This deliberately uses the Codex CLI instead of LSP or MCP. LSP is built for language-server diagnostics and editor features; MCP is useful when Codex needs external tools or private data. For "explain this selection", a short-lived CLI process is simpler and keeps the integration easy to install.

## Install

Clone the package into Sublime Text's `Packages` folder:

```sh
git clone https://github.com/gobijan/sublime-codex-explain.git "$HOME/Library/Application Support/Sublime Text/Packages/Codex Explain"
```

Then restart Sublime Text.

For local development, you can symlink a checkout instead:

```sh
ln -s /path/to/sublime-codex-explain "$HOME/Library/Application Support/Sublime Text/Packages/Codex Explain"
```

## Use

1. Open a project in Sublime Text.
2. Select code.
3. Run `Codex: Explain Selection` from the Command Palette or right-click menu.
4. Read the rendered `Codex Explain` sheet and use its copy links for answers, sections, or code blocks.
5. Run `Codex: Ask Follow-up` to continue from the last explanation.

Run `Codex: Cancel Explanation` if a request takes too long.
Run `Codex: Back to Explained Code` to jump from the sheet back to the source view.
Run `Codex: Hide Explanation` to dismiss popup or inline phantom modes.

By default, the Codex sheet opens as a rendered minihtml view in a right-side split and receives focus. This keeps the source file visible, keeps documentation links clickable, and provides command-based copy links for the latest answer, full answer, sections, and code blocks. Minihtml is not a normal selectable text buffer, so arbitrary drag-selection inside the rendered sheet is not supported. Set `sheet_placement` to `active` if you prefer a normal tab in the current group.

Documentation links are generated locally. Rails selections can show Rails Guides/API links such as Active Record Validations, Associations, Query Interface, Routing, Action Controller, and Active Support. Go selections can show `pkg.go.dev` links for detected packages plus the Go standard library, Effective Go, and the language spec. Ruby, JavaScript/TypeScript, Python, and CSS have basic official-doc link detection too.

## Troubleshooting

If the command seems to disappear without feedback, restart Sublime Text and try again.

### Sublime Text dev builds / Python 3.14

This plugin is compatible with Sublime Text dev build 4205 and Python 3.14. It also avoids modern `subprocess.Popen(text=..., encoding=...)` keyword arguments so it keeps working if Sublime loads the package in an older plugin host. Codex input/output is encoded and decoded as UTF-8 manually.

If the console shows `ModuleNotFoundError: No module named 'tree_sitter_languages'`, that comes from the separate TreeSitter package. Package Control currently reports that `tree-sitter-languages` is not available for Python 3.14, so that traceback is unrelated to Codex Explain.

The plugin now shows a stable rendered `Codex Explain` sheet immediately with `Thinking...`, unless `display_mode` is set to `popup`, `phantom`, or `panel`. If nothing appears, open `View -> Show Console` and run:

```py
view.run_command("codex_explain_selection")
```

Expected signals:

- Console prints `Codex Explain: command invoked`.
- The sheet, popup, or inline phantom shows `Thinking...` before the CLI call finishes.
- The output panel still contains the project root and resolved Codex binary when `show_output_panel` is enabled.
- If something fails before Codex starts, the traceback appears in the output panel.

## Settings

Open `Preferences: Package Settings -> Codex Explain -> Settings` once a menu entry is added, or edit `Codex Explain.sublime-settings` directly.

Important settings:

- `codex_binary`: path or command name for Codex. Default: `codex`.
- `codex_path_hints`: fallback binary paths for GUI-launched Sublime Text.
- `model`: optional Codex model override.
- `model_reasoning_effort`: Codex reasoning effort for quick explanations. Default: `medium`; set to `""` to inherit your global Codex config.
- `profile`: optional Codex profile override.
- `approval_policy`: Codex approval behavior. Default: `never`; set to `""` to omit the flag.
- `debug`: print `Codex Explain: ...` lines to the Sublime console.
- `response_language`: default answer language. Default: `English`.
- `show_relevant_docs`: show locally detected official documentation links. Default: `true`.
- `max_doc_links`: maximum number of documentation links to show. Default: `10`.
- `display_mode`: where answers appear. Values: `sheet`, `popup`, `phantom`, or `panel`. Default: `sheet`.
- `sheet_placement`: where the rendered sheet opens. Values: `right_split` or `active`. Default: `right_split`.
- `focus_sheet`: focus the rendered sheet when starting/updating an answer. Default: `true`.
- `show_output_panel`: also show the full output panel while using `sheet`, `popup`, or `phantom`.
- `max_inline_chars`: maximum answer characters shown in popup/phantom before truncating.
- `popup_max_width` and `popup_max_height`: popup size limits in device-independent pixels.
- `context_lines`: surrounding lines included with the selected code.
- `timeout_seconds`: maximum runtime for one explanation.

## Notes

The plugin does not edit files. Codex still runs with read-only project access so it can inspect nearby files if the agent decides that helps the explanation.
