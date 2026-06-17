import html
import os
import re
import shutil
import subprocess
import threading
import traceback

import sublime
import sublime_plugin


SETTINGS_FILE = "Codex Explain.sublime-settings"
PANEL_NAME = "codex_explain"
STATUS_KEY = "codex_explain"
LOG_PREFIX = "Codex Explain:"

_RUNNING_PROCESSES = {}
_CANCELLED_WINDOWS = set()
_PHANTOMS = {}
_HTML_SHEETS = {}
_COPY_CHUNKS = {}
_COPY_CHUNK_COUNTER = 0
_LAST_EXPLANATIONS = {}
_LAST_VIEW_BY_WINDOW = {}


def _settings():
    return sublime.load_settings(SETTINGS_FILE)


def _debug(message):
    settings = _settings()
    if settings.get("debug", True):
        print("{} {}".format(LOG_PREFIX, message))


def _safe_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_utf8_bytes(text):
    if isinstance(text, bytes):
        return text
    return text.encode("utf-8")


def _from_utf8_bytes(data):
    if isinstance(data, str):
        return data
    if data is None:
        return ""
    return data.decode("utf-8", "replace")


def _toml_string(value):
    value = str(value)
    return '"{}"'.format(value.replace("\\", "\\\\").replace('"', '\\"'))


def _shorten(text, max_chars):
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n\n[Open the full answer for the rest.]"


def _window_key(window):
    return window.id() if window else 0


def _view_key(view):
    return view.id() if view else 0


def _window_by_id(window_id):
    if not window_id:
        return None
    window_id = _safe_int(window_id, 0)
    for window in sublime.windows():
        if window.id() == window_id:
            return window
    return None


def _display_mode(settings):
    mode = (settings.get("display_mode", "sheet") or "sheet").lower()
    if mode in ("inline", "phantoms"):
        return "phantom"
    if mode not in ("sheet", "popup", "phantom", "panel"):
        return "sheet"
    return mode


def _show_panel_for_mode(settings, mode):
    return mode == "panel" or bool(settings.get("show_output_panel", False))


def _add_doc_link(links, title, url, reason=""):
    if any(existing["url"] == url for existing in links):
        return
    links.append({
        "title": title,
        "url": url,
        "reason": reason,
    })


def _looks_like_rails(root, file_name, text):
    file_name = file_name or ""
    lower_text = text.lower()
    return (
        "/app/" in file_name
        or "/config/routes" in file_name
        or os.path.exists(os.path.join(root, "config", "application.rb"))
        or "applicationrecord" in lower_text
        or "active_record" in lower_text
    )


def _has_any(text, needles):
    return any(needle in text for needle in needles)


def _ruby_doc_links(links, text):
    _add_doc_link(links, "Ruby API Documentation", "https://docs.ruby-lang.org/en/master/", "Core Ruby classes and methods")
    if _has_any(text, ["strip", "downcase", "upcase", "gsub", "split", "join"]):
        _add_doc_link(links, "Ruby String", "https://docs.ruby-lang.org/en/master/String.html", "String methods used in the selection or nearby context")
    if _has_any(text, ["each", "map", "select", "reject", "filter", "reduce", "inject", "any?", "all?"]):
        _add_doc_link(links, "Ruby Enumerable", "https://docs.ruby-lang.org/en/master/Enumerable.html", "Collection iteration and transformation")
    if _has_any(text, ["=~", ".match", ".scan", "regexp.new"]):
        _add_doc_link(links, "Ruby Regexp", "https://docs.ruby-lang.org/en/master/Regexp.html", "Regular expression syntax and behavior")


def _rails_doc_links(links, text):
    _add_doc_link(links, "Rails Guides", "https://guides.rubyonrails.org/", "Rails framework guides index")
    if _has_any(text, ["applicationrecord", "activerecord", "active_record"]):
        _add_doc_link(links, "Active Record Basics", "https://guides.rubyonrails.org/active_record_basics.html", "Active Record model fundamentals")
    if _has_any(text, ["validates", "validate ", "validates_", "presence:", "uniqueness:", "length:", "format:"]):
        _add_doc_link(links, "Active Record Validations Guide", "https://guides.rubyonrails.org/active_record_validations.html", "Model validation concepts and options")
        _add_doc_link(links, "ActiveRecord::Validations API", "https://api.rubyonrails.org/classes/ActiveRecord/Validations/ClassMethods.html", "Validation helper method reference")
    if _has_any(text, ["has_many", "belongs_to", "has_one", "has_and_belongs_to_many"]):
        _add_doc_link(links, "Active Record Associations Guide", "https://guides.rubyonrails.org/association_basics.html", "Association macros and behavior")
        _add_doc_link(links, "ActiveRecord::Associations API", "https://api.rubyonrails.org/classes/ActiveRecord/Associations/ClassMethods.html", "Association macro reference")
    if _has_any(text, ["before_save", "after_save", "before_create", "after_create", "before_validation", "after_commit"]):
        _add_doc_link(links, "Active Record Callbacks Guide", "https://guides.rubyonrails.org/active_record_callbacks.html", "Lifecycle callbacks")
    if _has_any(text, ["scope ", ".where", ".joins", ".includes", ".order", ".limit", ".find_by"]):
        _add_doc_link(links, "Active Record Query Interface", "https://guides.rubyonrails.org/active_record_querying.html", "Query methods and eager loading")
    if _has_any(text, ["applicationcontroller", "before_action", "params", "render ", "redirect_to"]):
        _add_doc_link(links, "Action Controller Overview", "https://guides.rubyonrails.org/action_controller_overview.html", "Controller actions, params, rendering and callbacks")
    if _has_any(text, ["resources ", "resource ", "get ", "post ", "patch ", "delete ", "routes.draw"]):
        _add_doc_link(links, "Rails Routing", "https://guides.rubyonrails.org/routing.html", "Routes and resourceful routing")
    if _has_any(text, ["blank?", "present?", "presence", "delegate ", "concern", "constantize"]):
        _add_doc_link(links, "Active Support Core Extensions", "https://guides.rubyonrails.org/active_support_core_extensions.html", "Rails additions to Ruby core classes")
    if _has_any(text, ["authenticatable", "confirmable", "devise", "recoverable", "rememberable", "trackable"]):
        _add_doc_link(links, "Devise README", "https://github.com/heartcombo/devise", "Authentication modules used by Devise")


def _go_doc_links(links, text):
    _add_doc_link(links, "Go Standard Library", "https://pkg.go.dev/std", "Standard library package index")
    _add_doc_link(links, "Effective Go", "https://go.dev/doc/effective_go", "Idiomatic Go guidance")
    if _has_any(text, ["interface", "struct", "defer", "go ", "select", "chan", " iota"]):
        _add_doc_link(links, "The Go Language Specification", "https://go.dev/ref/spec", "Language constructs and semantics")

    common_packages = {
        "context.": "context",
        "fmt.": "fmt",
        "http.": "net/http",
        "json.": "encoding/json",
        "errors.": "errors",
        "time.": "time",
        "sync.": "sync",
        "strings.": "strings",
        "slog.": "log/slog",
    }
    packages = []
    for marker, package in common_packages.items():
        if marker in text:
            packages.append(package)

    for match in re.finditer(r'(?m)^\s*import\s+"([^"]+)"', text):
        package = match.group(1)
        if package not in packages:
            packages.append(package)

    for block in re.finditer(r'(?ms)^\s*import\s*\((.*?)\)', text):
        for match in re.finditer(r'"([^"]+)"', block.group(1)):
            package = match.group(1)
            if package not in packages:
                packages.append(package)

    for package in packages[:4]:
        _add_doc_link(links, "Go package: {}".format(package), "https://pkg.go.dev/{}".format(package), "Package reference")


def _javascript_doc_links(links, text, is_typescript=False):
    _add_doc_link(links, "MDN JavaScript", "https://developer.mozilla.org/en-US/docs/Web/JavaScript", "JavaScript language reference")
    if is_typescript or _has_any(text, ["interface ", "type ", "as const", "implements "]):
        _add_doc_link(links, "TypeScript Handbook", "https://www.typescriptlang.org/docs/", "TypeScript language and tooling docs")
    if _has_any(text, ["react", "usestate", "useeffect", "jsx", "tsx"]):
        _add_doc_link(links, "React Reference", "https://react.dev/reference/react", "React APIs and hooks")
    if _has_any(text, ["fetch(", "request", "response", "headers"]):
        _add_doc_link(links, "MDN Fetch API", "https://developer.mozilla.org/en-US/docs/Web/API/Fetch_API", "Browser fetch requests")


def _python_doc_links(links, text):
    _add_doc_link(links, "Python Standard Library", "https://docs.python.org/3/library/", "Python standard library index")
    if _has_any(text, ["async def", "await ", "asyncio"]):
        _add_doc_link(links, "asyncio", "https://docs.python.org/3/library/asyncio.html", "Async IO and event loop APIs")
    if _has_any(text, ["dataclass", "@dataclass"]):
        _add_doc_link(links, "dataclasses", "https://docs.python.org/3/library/dataclasses.html", "Dataclass decorator and generated methods")
    if _has_any(text, ["re.", "re.compile", "regex"]):
        _add_doc_link(links, "re", "https://docs.python.org/3/library/re.html", "Regular expression operations")


def _relevant_doc_links(view, root, selected_text, context):
    settings = _settings()
    if not settings.get("show_relevant_docs", True):
        return []

    file_name = view.file_name() or ""
    syntax = _syntax_name(view).lower()
    extension = os.path.splitext(file_name)[1].lower()
    text = "\n".join([file_name, syntax, selected_text or "", context or ""]).lower()
    links = []

    is_ruby = extension in (".rb", ".rake") or "ruby" in syntax
    is_go = extension == ".go" or "go" == syntax
    is_typescript = extension in (".ts", ".tsx") or "typescript" in syntax
    is_javascript = extension in (".js", ".jsx", ".mjs", ".cjs") or "javascript" in syntax or is_typescript
    is_python = extension == ".py" or "python" in syntax
    is_css = extension in (".css", ".scss", ".sass", ".less") or "css" in syntax

    if is_ruby:
        if _looks_like_rails(root, file_name, text):
            _rails_doc_links(links, text)
        _ruby_doc_links(links, text)
    if is_go:
        _go_doc_links(links, text)
    if is_javascript:
        _javascript_doc_links(links, text, is_typescript=is_typescript)
    if is_python:
        _python_doc_links(links, text)
    if is_css:
        _add_doc_link(links, "MDN CSS", "https://developer.mozilla.org/en-US/docs/Web/CSS", "CSS property and syntax reference")

    max_links = _safe_int(settings.get("max_doc_links"), 8)
    return links[:max_links] if max_links > 0 else links


def _extra_env(settings):
    env = os.environ.copy()
    extra_path = settings.get("extra_path", [])
    if isinstance(extra_path, list) and extra_path:
        env["PATH"] = os.pathsep.join(extra_path + [env.get("PATH", "")])
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("LC_ALL", "en_US.UTF-8")
    env.setdefault("LC_CTYPE", "en_US.UTF-8")
    return env


def _resolve_codex_binary(settings, env):
    configured = settings.get("codex_binary", "codex")
    if configured and os.path.isabs(configured) and os.path.exists(configured):
        return configured

    if configured:
        found = shutil.which(configured, path=env.get("PATH"))
        if found:
            return found

    for path in settings.get("codex_path_hints", []):
        if os.path.exists(path):
            return path

    return configured or "codex"


def _is_path_inside(folder, path):
    try:
        folder = os.path.abspath(folder)
        path = os.path.abspath(path)
        relative = os.path.relpath(path, folder)
        return relative == "." or not relative.startswith(".." + os.sep)
    except ValueError:
        return False


def _best_project_root(window, view):
    file_name = view.file_name()
    folders = window.folders() if window else []

    if file_name:
        matching_folders = []
        for folder in folders:
            if _is_path_inside(folder, file_name):
                matching_folders.append(folder)
        if matching_folders:
            return max(matching_folders, key=len)
        return os.path.dirname(file_name)

    if folders:
        return folders[0]

    return os.path.expanduser("~")


def _selection_payload(view, max_chars):
    selections = []

    for region in view.sel():
        if region.empty():
            line = view.line(region)
            text = view.substr(line)
            region = line
        else:
            text = view.substr(region)

        selections.append({
            "region": region,
            "text": text,
        })

    selected_text = "\n\n--- selection break ---\n\n".join(item["text"] for item in selections)
    truncated = False

    if max_chars > 0 and len(selected_text) > max_chars:
        selected_text = selected_text[:max_chars]
        truncated = True

    return selections, selected_text, truncated


def _context_excerpt(view, selections, context_lines, max_chars):
    if context_lines <= 0 or not selections:
        return ""

    start_rows = []
    end_rows = []
    for item in selections:
        region = item["region"]
        start_rows.append(view.rowcol(region.begin())[0])
        end_rows.append(view.rowcol(region.end())[0])

    first_row = max(0, min(start_rows) - context_lines)
    last_row = min(view.rowcol(view.size())[0], max(end_rows) + context_lines)

    start_point = view.text_point(first_row, 0)
    last_line = view.line(view.text_point(last_row, 0))
    excerpt = view.substr(sublime.Region(start_point, last_line.end()))

    if max_chars > 0 and len(excerpt) > max_chars:
        return excerpt[:max_chars] + "\n\n[context truncated]"

    return excerpt


def _syntax_name(view):
    syntax = view.settings().get("syntax") or ""
    if not syntax:
        return "Plain Text"
    return os.path.splitext(os.path.basename(syntax))[0]


def _selection_summary(view, selections):
    parts = []
    for item in selections:
        region = item["region"]
        start_row, start_col = view.rowcol(region.begin())
        end_row, end_col = view.rowcol(region.end())
        parts.append("{}:{}-{}:{}".format(start_row + 1, start_col + 1, end_row + 1, end_col + 1))
    return ", ".join(parts)


def _build_prompt(view, root, selections, selected_text, truncated):
    settings = _settings()
    response_language = settings.get("response_language", "English")
    context_lines = _safe_int(settings.get("context_lines"), 80)
    max_context_chars = _safe_int(settings.get("max_context_chars"), 30000)
    context = _context_excerpt(view, selections, context_lines, max_context_chars)
    file_name = view.file_name() or "(unsaved file)"
    truncation_note = "\nThe selected code was truncated to the configured maximum length." if truncated else ""

    return """You are explaining code selected in Sublime Text.

Reply in {response_language}. Explain what the selected code does, including important inputs,
outputs, side effects, control flow, and any surprising edge cases. Be concrete and concise.
Use read-only project context if it helps, but do not modify files.

Project root: {root}
File: {file_name}
Syntax: {syntax}
Selection: {selection_summary}{truncation_note}

Surrounding context:
<context>
{context}
</context>

Selected code:
<selected_code>
{selected_text}
</selected_code>
""".format(
        response_language=response_language,
        root=root,
        file_name=file_name,
        syntax=_syntax_name(view),
        selection_summary=_selection_summary(view, selections),
        truncation_note=truncation_note,
        context=context,
        selected_text=selected_text,
    )


def _panel(window):
    panel = window.create_output_panel(PANEL_NAME)
    panel.settings().set("word_wrap", True)
    panel.settings().set("line_numbers", False)
    panel.settings().set("gutter", False)
    try:
        panel.assign_syntax("Packages/Markdown/Markdown.sublime-syntax")
    except Exception:
        pass
    return panel


def _clear_panel(window):
    panel = _panel(window)
    panel.set_read_only(False)
    panel.run_command("select_all")
    panel.run_command("left_delete")
    panel.set_read_only(True)


def _append_panel(window, text, show=True):
    panel = _panel(window)
    panel.set_read_only(False)
    panel.run_command("append", {"characters": text, "scroll_to_end": True})
    panel.set_read_only(True)
    if show:
        window.run_command("show_panel", {"panel": "output." + PANEL_NAME})


def _replace_panel(window, text, show=True):
    _clear_panel(window)
    _append_panel(window, text, show=show)


def _show_error(window, message):
    sublime.set_timeout(lambda: _append_panel(window, "\n\n**Error**\n\n{}\n".format(message)), 0)


def _panel_text(session, include_docs=True):
    parts = [
        "# Codex Explain",
        "",
        "File: `{}`".format(session.get("file_name") or "unsaved file"),
        "Selection: `{}`".format(session.get("selection_summary") or ""),
    ]

    doc_links = session.get("doc_links") or []
    if include_docs and doc_links:
        parts.extend([
            "",
            "## Relevant Docs",
            "",
        ])
        for link in doc_links:
            reason = link.get("reason") or ""
            suffix = " - {}".format(reason) if reason else ""
            parts.append("- [{}]({}){}".format(link.get("title") or link.get("url"), link.get("url"), suffix))

    parts.extend([
        "",
        "## Explanation",
        "",
        session.get("initial_answer") or session.get("last_answer") or "",
    ])

    for index, item in enumerate(session.get("history") or [], 1):
        parts.extend([
            "",
            "## Follow-up {}".format(index),
            "",
            "**Question:** {}".format(item.get("question") or ""),
            "",
            item.get("answer") or "",
        ])

    return "\n".join(parts).rstrip() + "\n"


def _docs_html(doc_links):
    if not doc_links:
        return ""

    items = []
    for link in doc_links:
        title = html.escape(link.get("title") or link.get("url") or "Documentation")
        url = html.escape(link.get("url") or "")
        reason = html.escape(link.get("reason") or "")
        reason_html = " <span>{}</span>".format(reason) if reason else ""
        items.append('<li><a href="{url}">{title}</a>{reason}</li>'.format(
            url=url,
            title=title,
            reason=reason_html,
        ))

    return """<div class="docs">
    <div class="docs-title">Relevant docs</div>
    <ul>{items}</ul>
</div>""".format(items="".join(items))


def _html_card(title, body, subtitle="", state="answer", doc_links=None):
    safe_title = html.escape(title or "Codex Explain")
    safe_subtitle = html.escape(subtitle or "")
    safe_body = html.escape(body or "")
    state_class = html.escape(state or "answer")
    docs = _docs_html(doc_links or [])

    return """<body id="codex-explain">
<style>
    .card {{
        margin: 0;
        padding: 0.75rem 0.85rem;
        border-radius: 0.45rem;
        border: 1px solid #d0d7de;
        background-color: #ffffff;
        color: #24292f;
    }}
    html.dark .card {{
        border-color: #3d444d;
        background-color: #161b22;
        color: #f0f3f6;
    }}
    .title {{
        font-weight: bold;
        color: #0969da;
        margin-bottom: 0.25rem;
    }}
    html.dark .title {{
        color: #6cb6ff;
    }}
    .subtitle {{
        color: #59636e;
        font-size: 0.9rem;
        margin-bottom: 0.6rem;
    }}
    html.dark .subtitle {{
        color: #9198a1;
    }}
    .body {{
        white-space: pre-wrap;
        line-height: 1.35;
    }}
    .loading .body {{
        color: #59636e;
        font-style: italic;
    }}
    html.dark .loading .body {{
        color: #9198a1;
    }}
    .error .body {{
        color: #cf222e;
    }}
    html.dark .error .body {{
        color: #ff7b72;
    }}
    .actions {{
        margin-top: 0.75rem;
        padding-top: 0.5rem;
        border-top: 1px solid #d8dee4;
    }}
    .sep {{
        color: #8c959f;
        margin-right: 0.85rem;
    }}
    .docs {{
        margin-top: 0.75rem;
        padding-top: 0.5rem;
        border-top: 1px solid #d8dee4;
    }}
    .docs-title {{
        font-weight: bold;
        margin-bottom: 0.3rem;
    }}
    .docs span {{
        color: #59636e;
    }}
    html.dark .actions {{
        border-top-color: #3d444d;
    }}
    html.dark .sep {{
        color: #6e7681;
    }}
    html.dark .docs {{
        border-top-color: #3d444d;
    }}
    html.dark .docs span {{
        color: #9198a1;
    }}
    a {{
        color: #0969da;
        text-decoration: none;
        margin-right: 0.85rem;
    }}
    html.dark a {{
        color: #6cb6ff;
    }}
</style>
<div class="card {state_class}">
    <div class="title">{safe_title}</div>
    <div class="subtitle">{safe_subtitle}</div>
    <div class="body">{safe_body}</div>
    {docs}
    <div class="actions">
        <a href="codex-explain:follow-up">Ask follow-up </a><span class="sep">| </span>
        <a href="codex-explain:panel">Full answer </a><span class="sep">| </span>
        <a href="codex-explain:copy">Copy </a><span class="sep">| </span>
        <a href="codex-explain:hide">Hide</a>
    </div>
</div>
</body>""".format(
        state_class=state_class,
        safe_title=safe_title,
        safe_subtitle=safe_subtitle,
        safe_body=safe_body,
        docs=docs,
    )


def _subl_command_href(command, args=None):
    href = "subl:{}".format(command)
    if args:
        href = "{} {}".format(href, sublime.encode_value(args))
    return html.escape(href, quote=True)


def _reset_copy_chunks(window_id):
    prefix = "{}:".format(_safe_int(window_id, 0))
    for chunk_id in list(_COPY_CHUNKS.keys()):
        if chunk_id.startswith(prefix):
            _COPY_CHUNKS.pop(chunk_id, None)


def _register_copy_chunk(window_id, text):
    global _COPY_CHUNK_COUNTER
    _COPY_CHUNK_COUNTER += 1
    chunk_id = "{}:{}".format(_safe_int(window_id, 0), _COPY_CHUNK_COUNTER)
    _COPY_CHUNKS[chunk_id] = text or ""
    return chunk_id


def _copy_chunk_link(window_id, label, text, extra_class="", compact=True):
    if not (text or "").strip():
        return ""

    href = _subl_command_href("codex_explain_copy_chunk", {
        "chunk_id": _register_copy_chunk(window_id, text),
    })
    classes = "{}{}".format("copy-link" if compact else "", extra_class).strip()
    class_attr = ' class="{}"'.format(html.escape(classes, quote=True)) if classes else ""
    return '<a{class_attr} href="{href}">{label}</a>'.format(
        class_attr=class_attr,
        href=href,
        label=html.escape(label),
    )


def _sheet_action_args(window=None, view=None, session=None):
    args = {}
    window_id = session.get("window_id") if session else _window_key(window)
    source_view_id = session.get("source_view_id") if session else _view_key(view)

    if window_id:
        args["window_id"] = window_id
    if source_view_id:
        args["source_view_id"] = source_view_id

    return args


def _sheet_actions(action_args=None, copy_text=None):
    action_args = action_args or {}
    follow_up_href = _subl_command_href("codex_explain_sheet_follow_up", action_args)
    copy_href = _subl_command_href("codex_explain_sheet_copy", action_args)
    focus_source_href = _subl_command_href("codex_explain_sheet_focus_source", action_args)
    window_id = action_args.get("window_id", 0)
    links = [
        '<a href="{}">Ask follow-up</a>'.format(follow_up_href),
        '<a href="{}">Copy latest</a>'.format(copy_href),
    ]

    copy_full_link = _copy_chunk_link(window_id, "Copy full answer", copy_text, compact=False)
    if copy_full_link:
        links.append(copy_full_link)

    links.append('<a href="{}">Back to code</a>'.format(focus_source_href))
    return '<div class="actions">{}</div>'.format(' | '.join(links))


def _render_emphasis_escaped(text):
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", text)
    return text


def _render_non_code_inline(text):
    link_re = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
    parts = []
    pos = 0

    for match in link_re.finditer(text):
        parts.append(_render_emphasis_escaped(html.escape(text[pos:match.start()])))
        label = _render_emphasis_escaped(html.escape(match.group(1)))
        url = html.escape(match.group(2), quote=True)
        parts.append('<a href="{url}">{label}</a>'.format(url=url, label=label))
        pos = match.end()

    parts.append(_render_emphasis_escaped(html.escape(text[pos:])))
    return "".join(parts)


def _render_inline_markdown(text):
    parts = []
    for token in re.split(r"(`[^`\n]+`)", text or ""):
        if len(token) >= 2 and token.startswith("`") and token.endswith("`"):
            parts.append("<code>{}</code>".format(html.escape(token[1:-1])))
        else:
            parts.append(_render_non_code_inline(token))
    return "".join(parts)


def _markdown_section_map(lines):
    sections = {}
    for index, line in enumerate(lines):
        match = re.match(r"^(#{1,3})\s+(.+?)\s*#*\s*$", line)
        if not match:
            continue

        level = len(match.group(1))
        end = len(lines)
        for next_index in range(index + 1, len(lines)):
            next_match = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", lines[next_index])
            if next_match and len(next_match.group(1)) <= level:
                end = next_index
                break

        text = "\n".join(lines[index:end]).strip()
        if text:
            sections[index] = text + "\n"
    return sections


def _render_markdown_to_minihtml(markdown, window_id=0):
    lines = (markdown or "").splitlines()
    sections = _markdown_section_map(lines)
    rendered = []
    paragraph = []
    list_type = None
    list_items = []
    index = 0

    def flush_paragraph():
        if paragraph:
            rendered.append("<p>{}</p>".format(_render_inline_markdown(" ".join(paragraph).strip())))
            paragraph[:] = []

    def flush_list():
        nonlocal list_type
        if list_items:
            if list_type == "ul":
                items = "".join("<li>{}</li>".format(item) for item in list_items)
                rendered.append("<ul>{}</ul>".format(items))
            else:
                items = "".join(
                    '<div class="ordered-item">{} {}</div>'.format(html.escape(marker), item)
                    for marker, item in list_items
                )
                rendered.append('<div class="ordered-list">{}</div>'.format(items))
            list_items[:] = []
            list_type = None

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if not stripped:
            flush_paragraph()
            flush_list()
            index += 1
            continue

        if stripped.startswith("```"):
            flush_paragraph()
            flush_list()
            language = stripped[3:].strip()
            index += 1
            code_lines = []
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            if index < len(lines):
                index += 1

            code_text = "\n".join(code_lines)
            copy_link = _copy_chunk_link(window_id, "Copy code", code_text, " code-copy")
            language_label = html.escape(language) if language else "Code"
            header_separator = " | " if copy_link else ""
            rendered.append("""<div class="code-block">
    <div class="code-header">{language_label}{header_separator}{copy_link}</div>
    <code>{code}</code>
</div>""".format(
                language_label=language_label,
                header_separator=header_separator,
                copy_link=copy_link,
                code=html.escape(code_text),
            ))
            continue

        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            flush_paragraph()
            flush_list()
            level = min(len(heading.group(1)), 6)
            copy_link = ""
            if level <= 3:
                copy_link = _copy_chunk_link(window_id, "Copy section", sections.get(index, ""), " section-copy")
            rendered.append("<h{level}>{text}</h{level}>".format(
                level=level,
                text=_render_inline_markdown(heading.group(2).strip()),
            ))
            if copy_link:
                rendered.append('<div class="section-tools">{}</div>'.format(copy_link))
            index += 1
            continue

        unordered = re.match(r"^\s*[-*+]\s+(.+)$", line)
        ordered = re.match(r"^\s*(\d+[.)])\s+(.+)$", line)
        if unordered or ordered:
            flush_paragraph()
            item_type = "ul" if unordered else "ol"
            if list_type and list_type != item_type:
                flush_list()
            list_type = item_type
            if unordered:
                list_items.append(_render_inline_markdown(unordered.group(1).strip()))
            else:
                list_items.append((ordered.group(1), _render_inline_markdown(ordered.group(2).strip())))
            index += 1
            continue

        flush_list()
        paragraph.append(stripped)
        index += 1

    flush_paragraph()
    flush_list()
    return "\n".join(rendered) if rendered else "<p></p>"


def _sheet_body_for_session(session):
    parts = [
        "File: `{}`".format(session.get("file_name") or "unsaved file"),
        "Selection: `{}`".format(session.get("selection_summary") or ""),
        "",
        "## Explanation",
        "",
        session.get("initial_answer") or session.get("last_answer") or "",
    ]

    for index, item in enumerate(session.get("history") or [], 1):
        parts.extend([
            "",
            "## Follow-up {}".format(index),
            "",
            "**Question:** {}".format(item.get("question") or ""),
            "",
            item.get("answer") or "",
        ])

    return "\n".join(parts).rstrip() + "\n"


def _sheet_html(title, body, subtitle="", state="answer", include_actions=True, doc_links=None, action_args=None, copy_text=None):
    safe_title = html.escape(title or "Codex Explain")
    safe_subtitle = html.escape(subtitle or "")
    state_class = html.escape(state or "answer")
    action_args = action_args or {}
    window_id = action_args.get("window_id", 0)
    _reset_copy_chunks(window_id)
    actions = _sheet_actions(action_args, copy_text=copy_text) if include_actions else ""
    docs = _docs_html(doc_links or [])
    rendered_body = _render_markdown_to_minihtml(body or "", window_id=window_id)

    return """<body id="codex-explain-sheet">
<style>
    .page {{
        margin: 0;
        padding: 1.2rem 1.35rem 2rem 1.35rem;
        color: #24292f;
        background-color: #ffffff;
        line-height: 1.42;
    }}
    html.dark .page {{
        color: #f0f3f6;
        background-color: #0d1117;
    }}
    .kicker {{
        color: #59636e;
        font-size: 0.88rem;
        margin-bottom: 0.35rem;
    }}
    html.dark .kicker {{
        color: #9198a1;
    }}
    .title {{
        color: #0969da;
        font-size: 1.35rem;
        font-weight: bold;
        margin-bottom: 0.7rem;
    }}
    html.dark .title {{
        color: #6cb6ff;
    }}
    .content {{
        margin-top: 0.8rem;
    }}
    .content p {{
        margin: 0 0 0.85rem 0;
    }}
    .content h1, .content h2, .content h3, .content h4, .content h5, .content h6 {{
        margin: 1.1rem 0 0.55rem 0;
        color: #0969da;
        font-weight: bold;
    }}
    html.dark .content h1, html.dark .content h2, html.dark .content h3, html.dark .content h4, html.dark .content h5, html.dark .content h6 {{
        color: #6cb6ff;
    }}
    .content h1 {{
        font-size: 1.25rem;
    }}
    .content h2 {{
        font-size: 1.1rem;
    }}
    .content h3, .content h4, .content h5, .content h6 {{
        font-size: 1rem;
    }}
    .section-tools {{
        margin: 0 0 0.75rem 0;
        color: #59636e;
        font-size: 0.86rem;
    }}
    html.dark .section-tools {{
        color: #9198a1;
    }}
    .content ul, .content ol {{
        margin-top: 0.25rem;
        margin-bottom: 0.85rem;
    }}
    .content li {{
        margin-bottom: 0.25rem;
    }}
    .ordered-list {{
        margin: 0.25rem 0 0.85rem 0;
    }}
    .ordered-item {{
        margin-bottom: 0.35rem;
    }}
    .content code {{
        font-family: monospace;
        background-color: #f6f8fa;
        color: #24292f;
        padding: 0.05rem 0.22rem;
        border-radius: 0.22rem;
    }}
    html.dark .content code {{
        background-color: #161b22;
        color: #f0f3f6;
    }}
    .code-block {{
        margin: 0.75rem 0 1rem 0;
        border: 1px solid #d8dee4;
        border-radius: 0.35rem;
        background-color: #f6f8fa;
    }}
    html.dark .code-block {{
        border-color: #3d444d;
        background-color: #161b22;
    }}
    .code-header {{
        padding: 0.35rem 0.55rem;
        color: #59636e;
        border-bottom: 1px solid #d8dee4;
    }}
    html.dark .code-header {{
        color: #9198a1;
        border-bottom-color: #3d444d;
    }}
    .code-block code {{
        display: block;
        white-space: pre-wrap;
        padding: 0.7rem 0.8rem;
        background-color: transparent;
        border-radius: 0;
    }}
    .loading .content {{
        color: #59636e;
        font-style: italic;
    }}
    html.dark .loading .content {{
        color: #9198a1;
    }}
    .error .content {{
        color: #cf222e;
    }}
    html.dark .error .content {{
        color: #ff7b72;
    }}
    .actions {{
        margin: 0.9rem 0 1.1rem 0;
        padding: 0.65rem 0;
        border-top: 1px solid #d8dee4;
        border-bottom: 1px solid #d8dee4;
    }}
    .sep {{
        color: #8c959f;
        margin-right: 1rem;
    }}
    .docs {{
        margin: 0.9rem 0 1.1rem 0;
        padding: 0.75rem 0.9rem;
        border: 1px solid #d8dee4;
        border-radius: 0.35rem;
        background-color: #f6f8fa;
    }}
    .docs-title {{
        font-weight: bold;
        margin-bottom: 0.4rem;
    }}
    .docs ul {{
        margin-top: 0.35rem;
        margin-bottom: 0;
    }}
    .docs span {{
        color: #59636e;
    }}
    html.dark .actions {{
        border-color: #3d444d;
    }}
    html.dark .sep {{
        color: #6e7681;
    }}
    html.dark .docs {{
        border-color: #3d444d;
        background-color: #161b22;
    }}
    html.dark .docs span {{
        color: #9198a1;
    }}
    a {{
        color: #0969da;
        text-decoration: none;
    }}
    html.dark a {{
        color: #6cb6ff;
    }}
    .actions a {{
        margin-right: 1rem;
    }}
    .copy-link {{
        font-size: 0.86rem;
    }}
</style>
<div class="page {state_class}">
    <div class="kicker">{safe_subtitle}</div>
    <div class="title">{safe_title}</div>
    {actions}
    {docs}
    <div class="content">{rendered_body}</div>
</div>
</body>""".format(
        state_class=state_class,
        safe_title=safe_title,
        safe_subtitle=safe_subtitle,
        rendered_body=rendered_body,
        actions=actions,
        docs=docs,
    )


def _sheet_html_for_session(session):
    subtitle = "{} - {}".format(
        session.get("file_name") or "unsaved file",
        session.get("selection_summary") or "selection",
    )
    return _sheet_html(
        "Codex Explain",
        _sheet_body_for_session(session),
        subtitle=subtitle,
        state="answer",
        doc_links=session.get("doc_links") or [],
        action_args=_sheet_action_args(session=session),
        copy_text=_panel_text(session),
    )


def _sheet_name(session=None):
    if session and session.get("file_name"):
        return "Codex Explain: {}".format(os.path.basename(session.get("file_name")))
    return "Codex Explain"


def _sheet_is_valid(sheet):
    if not sheet:
        return False
    try:
        is_valid = getattr(sheet, "is_valid", None)
        if is_valid and not is_valid():
            return False
        return sheet.window() is not None
    except Exception:
        return False


def _sheet_target_group(window):
    settings = _settings()
    placement = (settings.get("sheet_placement", "right_split") or "right_split").lower()
    if placement in ("active", "current", "same"):
        return -1

    try:
        active_group = window.active_group()
        group_count = window.num_groups()
    except Exception:
        return -1

    if placement not in ("right_split", "right", "split"):
        return -1

    if group_count <= 1:
        try:
            window.set_layout({
                "cols": [0.0, 0.62, 1.0],
                "rows": [0.0, 1.0],
                "cells": [[0, 0, 1, 1], [1, 0, 2, 1]],
            })
            return 1
        except Exception:
            return -1

    if active_group + 1 < group_count:
        return active_group + 1

    return active_group


def _show_html_sheet(window, name, contents, focus=True):
    key = _window_key(window)
    sheet = _HTML_SHEETS.get(key)
    previous_view = window.active_view()

    if _sheet_is_valid(sheet):
        try:
            sheet.set_name(name)
        except Exception:
            pass
        sheet.set_contents(contents)
    else:
        sheet = window.new_html_sheet(name, contents, group=_sheet_target_group(window))
        _HTML_SHEETS[key] = sheet

    if focus:
        try:
            window.focus_sheet(sheet)
        except Exception:
            pass
    elif previous_view and previous_view.is_valid():
        try:
            window.focus_view(previous_view)
        except Exception:
            pass

    return sheet


def _show_sheet_content(view, title, body, subtitle="", state="answer", doc_links=None):
    window = view.window()
    if not window:
        return
    focus = bool(_settings().get("focus_sheet", True))
    body = body or ""
    _show_html_sheet(
        window,
        "Codex Explain",
        _sheet_html(
            title,
            body,
            subtitle,
            state,
            doc_links=doc_links,
            action_args=_sheet_action_args(window, view),
            copy_text=body if state != "loading" else None,
        ),
        focus=focus,
    )


def _show_sheet_session(view, session):
    window = view.window()
    if not window:
        return
    focus = bool(_settings().get("focus_sheet", True))
    _show_html_sheet(window, _sheet_name(session), _sheet_html_for_session(session), focus=focus)


def _phantom_set(view):
    key = _view_key(view)
    phantom_set = _PHANTOMS.get(key)
    if phantom_set is None:
        phantom_set = sublime.PhantomSet(view, "codex_explain")
        _PHANTOMS[key] = phantom_set
    return phantom_set


def _clear_phantom(view):
    phantom_set = _PHANTOMS.get(_view_key(view))
    if phantom_set:
        phantom_set.update([])


def _inline_region(view, region):
    if region:
        point = min(region.end(), view.size())
        return sublime.Region(point, point)
    return sublime.Region(0, 0)


def _show_inline(view, region, content, state="answer", subtitle="", doc_links=None):
    settings = _settings()
    mode = _display_mode(settings)
    if mode == "sheet":
        _clear_phantom(view)
        if view.is_popup_visible():
            view.hide_popup()
        session = _LAST_EXPLANATIONS.get(_view_key(view))
        if state == "answer" and session and (session.get("last_answer") or "") == (content or ""):
            _show_sheet_session(view, session)
        else:
            _show_sheet_content(view, "Codex Explain", content, subtitle=subtitle, state=state, doc_links=doc_links)
        return

    if mode == "panel":
        _clear_phantom(view)
        if view.is_popup_visible():
            view.hide_popup()
        return

    max_chars = _safe_int(settings.get("max_inline_chars"), 5000)
    html_content = _html_card(
        "Codex Explain",
        _shorten(content, max_chars),
        subtitle=subtitle,
        state=state,
        doc_links=doc_links,
    )

    point_region = _inline_region(view, region)
    location = point_region.begin()

    def on_navigate(href):
        _handle_ui_link(view.window(), view, href)

    if mode == "popup":
        _clear_phantom(view)
        view.show_popup(
            html_content,
            location=location,
            max_width=_safe_int(settings.get("popup_max_width"), 760),
            max_height=_safe_int(settings.get("popup_max_height"), 560),
            on_navigate=on_navigate,
        )
    elif mode == "phantom":
        if view.is_popup_visible():
            view.hide_popup()
        phantom = sublime.Phantom(point_region, html_content, sublime.LAYOUT_BELOW, on_navigate)
        _phantom_set(view).update([phantom])


def _handle_ui_link(window, view, href):
    if not window or not view:
        return

    if href == "codex-explain:follow-up":
        _open_follow_up_input(window, view)
    elif href == "codex-explain:panel":
        window.run_command("show_panel", {"panel": "output." + PANEL_NAME})
    elif href == "codex-explain:copy":
        session = _LAST_EXPLANATIONS.get(_view_key(view))
        if session:
            sublime.set_clipboard(session.get("last_answer") or "")
            sublime.status_message("Codex Explain: answer copied.")
    elif href == "codex-explain:hide":
        _clear_phantom(view)
        if view.is_popup_visible():
            view.hide_popup()


def _find_view(window, view_id):
    if not window or not view_id:
        return None
    for candidate in window.views():
        if candidate.id() == view_id:
            return candidate
    return None


def _source_view_for_window(window, source_view_id=None):
    if not window:
        return None
    view = _find_view(window, source_view_id)
    if view:
        return view
    view = _find_view(window, _LAST_VIEW_BY_WINDOW.get(_window_key(window)))
    if view:
        return view
    active = window.active_view()
    if active and active.id() in _LAST_EXPLANATIONS:
        return active
    return active


def _session_for_window(window, source_view_id=None):
    view = _source_view_for_window(window, source_view_id)
    if not view:
        return None, None
    return view, _LAST_EXPLANATIONS.get(_view_key(view))


def _codex_command(settings, codex_binary, root):
    cmd = [codex_binary]

    approval_policy = settings.get("approval_policy", "never")
    if approval_policy:
        cmd.extend(["--ask-for-approval", approval_policy])

    cmd.extend([
        "exec",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--color",
        "never",
        "-C",
        root,
    ])

    model = settings.get("model", "")
    if model:
        cmd.extend(["--model", model])

    profile = settings.get("profile", "")
    if profile:
        cmd.extend(["--profile", profile])

    reasoning_effort = settings.get("model_reasoning_effort", "medium")
    if reasoning_effort:
        cmd.extend(["-c", "model_reasoning_effort={}".format(_toml_string(reasoning_effort))])

    extra_args = settings.get("codex_extra_args", [])
    if isinstance(extra_args, list):
        cmd.extend(extra_args)

    cmd.append("-")
    return cmd


def _session_region(view, session):
    point = min(_safe_int(session.get("point"), 0), view.size())
    return sublime.Region(point, point)


def _record_session(view, root, prompt, result, region, selection_summary, previous_session=None, follow_up_question=None, doc_links=None):
    if previous_session:
        history = list(previous_session.get("history") or [])
        history.append({
            "question": follow_up_question or "",
            "answer": result,
        })
        session = {
            "root": previous_session.get("root") or root,
            "file_name": previous_session.get("file_name") or (view.file_name() or "unsaved file"),
            "syntax": previous_session.get("syntax") or _syntax_name(view),
            "selection_summary": previous_session.get("selection_summary") or selection_summary,
            "original_prompt": previous_session.get("original_prompt") or prompt,
            "initial_answer": previous_session.get("initial_answer") or previous_session.get("last_answer") or "",
            "history": history,
            "last_answer": result,
            "point": previous_session.get("point", region.end() if region else 0),
            "doc_links": previous_session.get("doc_links") or doc_links or [],
        }
    else:
        session = {
            "root": root,
            "file_name": view.file_name() or "unsaved file",
            "syntax": _syntax_name(view),
            "selection_summary": selection_summary,
            "original_prompt": prompt,
            "initial_answer": result,
            "history": [],
            "last_answer": result,
            "point": region.end() if region else 0,
            "doc_links": doc_links or [],
        }

    view_id = _view_key(view)
    session["source_view_id"] = view_id
    session["window_id"] = _window_key(view.window())
    _LAST_EXPLANATIONS[view_id] = session
    if view.window():
        _LAST_VIEW_BY_WINDOW[_window_key(view.window())] = view_id
    return session


def _build_follow_up_prompt(session, question):
    settings = _settings()
    response_language = settings.get("response_language", "English")
    history = [
        "Initial answer:\n{}".format(session.get("initial_answer") or session.get("last_answer") or "")
    ]

    for index, item in enumerate(session.get("history") or [], 1):
        history.append(
            "Follow-up {index} question:\n{question}\n\nFollow-up {index} answer:\n{answer}".format(
                index=index,
                question=item.get("question") or "",
                answer=item.get("answer") or "",
            )
        )

    return """You are answering a follow-up question about code previously selected in Sublime Text.

Reply in {response_language}. Be concrete, concise, and stay grounded in the original code context.
Use read-only project context if it helps, but do not modify files.

File: {file_name}
Syntax: {syntax}
Selection: {selection_summary}

Original prompt and code context:
<original_prompt>
{original_prompt}
</original_prompt>

Previous explanation history:
<history>
{history}
</history>

Follow-up question:
<question>
{question}
</question>
""".format(
        response_language=response_language,
        file_name=session.get("file_name") or "unsaved file",
        syntax=session.get("syntax") or "",
        selection_summary=session.get("selection_summary") or "",
        original_prompt=session.get("original_prompt") or "",
        history="\n\n---\n\n".join(history),
        question=question,
    )


def _open_follow_up_input(window, view):
    session = _LAST_EXPLANATIONS.get(_view_key(view))
    if not session:
        sublime.status_message("Codex Explain: run an explanation first.")
        _show_inline(view, None, "Run Codex: Explain Selection first, then ask a follow-up.", state="error")
        return

    def on_done(question):
        question = (question or "").strip()
        if question:
            _start_follow_up(view, question, session)

    window.show_input_panel("Codex follow-up:", "", on_done, None, None)


def _start_follow_up(view, question, session):
    root = session.get("root") or _best_project_root(view.window(), view)
    prompt = _build_follow_up_prompt(session, question)
    region = _session_region(view, session)
    subtitle = "Follow-up: {}".format(question)
    _run_codex_request(
        view,
        prompt,
        root,
        region,
        "Codex Follow-up",
        subtitle,
        session.get("selection_summary") or "",
        previous_session=session,
        follow_up_question=question,
        doc_links=session.get("doc_links") or [],
    )


def _run_codex_request(view, prompt, root, region, title, subtitle, selection_summary, previous_session=None, follow_up_question=None, doc_links=None):
    window = view.window()
    if not window:
        sublime.status_message("Codex Explain: no active window.")
        return

    key = _window_key(window)
    process = _RUNNING_PROCESSES.get(key)
    if process and process.poll() is None:
        _show_inline(view, region, "Codex is already running in this window.", state="loading", subtitle=subtitle)
        sublime.status_message("Codex Explain: already running.")
        return

    settings = _settings()
    mode = _display_mode(settings)
    show_panel = _show_panel_for_mode(settings, mode)
    env = _extra_env(settings)
    codex_binary = _resolve_codex_binary(settings, env)
    timeout_seconds = _safe_int(settings.get("timeout_seconds"), 180)
    cmd = _codex_command(settings, codex_binary, root)

    start_text = "# {title}\n\nFile: `{file}`\nSelection: `{selection}`\n\nRunning...\n\nProject root: `{root}`\nCodex binary: `{binary}`\n\n".format(
        title=title,
        file=view.file_name() or "unsaved file",
        selection=selection_summary,
        root=root,
        binary=codex_binary,
    )
    _replace_panel(window, start_text, show=show_panel)
    active_doc_links = doc_links or (previous_session.get("doc_links") if previous_session else []) or []
    _show_inline(view, region, "Thinking...", state="loading", subtitle=subtitle, doc_links=active_doc_links)
    view.set_status(STATUS_KEY, "Codex explaining selection...")
    sublime.status_message("Codex Explain: running Codex...")
    _debug("running {}".format(" ".join(cmd[:-1] + ["-"])))

    def worker():
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=root,
                env=env,
            )
            _RUNNING_PROCESSES[key] = proc
            stdout_data, stderr_data = proc.communicate(
                input=_to_utf8_bytes(prompt),
                timeout=timeout_seconds,
            )
            stdout = _from_utf8_bytes(stdout_data)
            stderr = _from_utf8_bytes(stderr_data)

            if proc.returncode == 0:
                result = stdout.strip() or "(Codex finished without a response.)"

                def on_success():
                    session = _record_session(
                        view,
                        root,
                        prompt,
                        result,
                        region,
                        selection_summary,
                        previous_session=previous_session,
                        follow_up_question=follow_up_question,
                        doc_links=active_doc_links,
                    )
                    _replace_panel(window, _panel_text(session), show=show_panel)
                    _show_inline(view, region, result, state="answer", subtitle=subtitle, doc_links=active_doc_links)

                sublime.set_timeout(on_success, 0)
            elif key in _CANCELLED_WINDOWS:
                pass
            else:
                message = stdout.strip()
                if stderr.strip():
                    message = "{}\n\nstderr:\n{}".format(message, stderr.strip()).strip()

                def on_error():
                    error = message or "Codex exited with status {}.".format(proc.returncode)
                    _replace_panel(window, "\n\n**Error**\n\n{}\n".format(error), show=True)
                    _show_inline(view, region, error, state="error", subtitle=subtitle)

                sublime.set_timeout(on_error, 0)
        except subprocess.TimeoutExpired:
            proc = _RUNNING_PROCESSES.get(key)
            if proc and proc.poll() is None:
                proc.kill()

            def on_timeout():
                message = "Codex timed out after {} seconds.".format(timeout_seconds)
                _replace_panel(window, "\n\n**Error**\n\n{}\n".format(message), show=True)
                _show_inline(view, region, message, state="error", subtitle=subtitle)

            sublime.set_timeout(on_timeout, 0)
        except FileNotFoundError:
            def on_missing_binary():
                message = "Could not find the `codex` binary. Set `codex_binary` in {}.".format(SETTINGS_FILE)
                _replace_panel(window, "\n\n**Error**\n\n{}\n".format(message), show=True)
                _show_inline(view, region, message, state="error", subtitle=subtitle)

            sublime.set_timeout(on_missing_binary, 0)
        except Exception:
            message = traceback.format_exc()

            def on_exception():
                _replace_panel(window, "\n\n**Error**\n\n{}\n".format(message), show=True)
                _show_inline(view, region, message, state="error", subtitle=subtitle)

            sublime.set_timeout(on_exception, 0)
        finally:
            current = _RUNNING_PROCESSES.get(key)
            if current is None or current.poll() is not None:
                _RUNNING_PROCESSES.pop(key, None)
            _CANCELLED_WINDOWS.discard(key)
            sublime.set_timeout(lambda: view.erase_status(STATUS_KEY), 0)

    threading.Thread(target=worker, daemon=True).start()


class CodexExplainSelectionCommand(sublime_plugin.TextCommand):
    def is_enabled(self):
        return self.view.size() > 0

    def run(self, edit):
        window = self.view.window()
        if not window:
            sublime.status_message("Codex Explain: no active window.")
            return

        sublime.status_message("Codex Explain: starting...")
        _debug("command invoked")

        try:
            self._run(window)
        except Exception:
            message = traceback.format_exc()
            _debug(message)
            _append_panel(window, "\n\n**Plugin error before Codex started**\n\n```\n{}\n```\n".format(message))
            sublime.status_message("Codex Explain: plugin error. See output panel.")

    def _run(self, window):
        key = _window_key(window)
        process = _RUNNING_PROCESSES.get(key)
        if process and process.poll() is None:
            _show_inline(self.view, None, "Codex is already running in this window.", state="loading")
            sublime.status_message("Codex Explain: already running.")
            return

        settings = _settings()
        max_chars = _safe_int(settings.get("max_selection_chars"), 20000)
        selections, selected_text, truncated = _selection_payload(self.view, max_chars)

        if not selected_text.strip():
            region = selections[-1]["region"] if selections else None
            _show_inline(self.view, region, "Select some code, or put the cursor on a non-empty line.", state="error")
            sublime.status_message("Codex Explain: select some code first.")
            return

        root = _best_project_root(window, self.view)
        prompt = _build_prompt(self.view, root, selections, selected_text, truncated)
        selection_summary = _selection_summary(self.view, selections)
        region = selections[-1]["region"] if selections else None
        context_lines = _safe_int(settings.get("context_lines"), 80)
        max_context_chars = _safe_int(settings.get("max_context_chars"), 30000)
        context = _context_excerpt(self.view, selections, context_lines, max_context_chars)
        doc_links = _relevant_doc_links(self.view, root, selected_text, context)
        _run_codex_request(
            self.view,
            prompt,
            root,
            region,
            "Codex Explain",
            selection_summary,
            selection_summary,
            doc_links=doc_links,
        )


class CodexCancelExplainCommand(sublime_plugin.WindowCommand):
    def is_enabled(self):
        process = _RUNNING_PROCESSES.get(_window_key(self.window))
        return bool(process and process.poll() is None)

    def run(self):
        process = _RUNNING_PROCESSES.get(_window_key(self.window))
        if not process or process.poll() is not None:
            return

        _CANCELLED_WINDOWS.add(_window_key(self.window))
        process.terminate()
        _append_panel(self.window, "\nCancelled.\n")
        sublime.status_message("Codex explanation cancelled.")


def _sheet_window(window_id):
    window = _window_by_id(window_id) or sublime.active_window()
    if not window:
        sublime.status_message("Codex Explain: no active window.")
    return window


class CodexExplainSheetFollowUpCommand(sublime_plugin.ApplicationCommand):
    def run(self, window_id=None, source_view_id=None):
        window = _sheet_window(window_id)
        if not window:
            return
        view, session = _session_for_window(window, source_view_id)
        if not view or not session:
            sublime.status_message("Codex Explain: run an explanation first.")
            return
        _open_follow_up_input(window, view)


class CodexExplainCopyChunkCommand(sublime_plugin.ApplicationCommand):
    def run(self, chunk_id=None):
        text = _COPY_CHUNKS.get(chunk_id or "")
        if text is None:
            sublime.status_message("Codex Explain: copy target expired.")
            return

        sublime.set_clipboard(text)
        sublime.status_message("Codex Explain: copied.")


class CodexExplainSheetCopyCommand(sublime_plugin.ApplicationCommand):
    def run(self, window_id=None, source_view_id=None):
        window = _sheet_window(window_id)
        if not window:
            return
        _, session = _session_for_window(window, source_view_id)
        if not session:
            sublime.status_message("Codex Explain: nothing to copy.")
            return
        sublime.set_clipboard(session.get("last_answer") or "")
        sublime.status_message("Codex Explain: answer copied.")


class CodexExplainSheetFocusSourceCommand(sublime_plugin.ApplicationCommand):
    def run(self, window_id=None, source_view_id=None):
        window = _sheet_window(window_id)
        if not window:
            return
        view = _source_view_for_window(window, source_view_id)
        if view:
            window.focus_view(view)


class CodexExplainFollowUpCommand(sublime_plugin.WindowCommand):
    def is_enabled(self, source_view_id=None):
        if not self.window:
            return False
        _, session = _session_for_window(self.window, source_view_id)
        return bool(session)

    def run(self, source_view_id=None):
        view, session = _session_for_window(self.window, source_view_id)
        if not view or not session:
            sublime.status_message("Codex Explain: run an explanation first.")
            return
        _open_follow_up_input(self.window, view)


class CodexExplainHideCommand(sublime_plugin.WindowCommand):
    def is_enabled(self):
        return bool(self.window and self.window.active_view())

    def run(self):
        view = self.window.active_view()
        if not view:
            return
        _clear_phantom(view)
        if view.is_popup_visible():
            view.hide_popup()


class CodexExplainCopyCommand(sublime_plugin.WindowCommand):
    def is_enabled(self, source_view_id=None):
        if not self.window:
            return False
        _, session = _session_for_window(self.window, source_view_id)
        return bool(session and session.get("last_answer"))

    def run(self, source_view_id=None):
        _, session = _session_for_window(self.window, source_view_id)
        if not session:
            sublime.status_message("Codex Explain: nothing to copy.")
            return
        sublime.set_clipboard(session.get("last_answer") or "")
        sublime.status_message("Codex Explain: answer copied.")


class CodexExplainFocusSourceCommand(sublime_plugin.WindowCommand):
    def is_enabled(self, source_view_id=None):
        return bool(self.window and _source_view_for_window(self.window, source_view_id))

    def run(self, source_view_id=None):
        view = _source_view_for_window(self.window, source_view_id)
        if view:
            self.window.focus_view(view)
