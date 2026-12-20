"""ORBIT dynamic intent router — local deterministic execution, follow-ups, interruptions, and LLM planning."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Literal
from urllib.parse import quote_plus

IntentCategory = Literal[
    "control",
    "local_windows",
    "browser_navigation",
    "browser_automation",
    "file_operation",
    "multi_step_task",
    "general_question",
    "screen_understanding",
]

SITE_SHORTCUTS: dict[str, tuple[str, str]] = {
    "youtube": ("YouTube", "https://www.youtube.com"),
    "linkedin": ("LinkedIn", "https://www.linkedin.com"),
    "github": ("GitHub", "https://github.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "google": ("Google", "https://www.google.com"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "gemini": ("Google Gemini", "https://gemini.google.com"),
    "stackoverflow": ("Stack Overflow", "https://stackoverflow.com"),
    "stack overflow": ("Stack Overflow", "https://stackoverflow.com"),
    "reddit": ("Reddit", "https://www.reddit.com"),
}

FOLDER_TRIGGERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "downloads": ("Downloads", ("downloads", "download folder", "my downloads")),
    "documents": ("Documents", ("documents", "my documents", "docs folder")),
    "desktop": ("Desktop", ("desktop folder", "my desktop")),
    "pictures": ("Pictures", ("pictures", "my pictures", "photos folder")),
}

CANCEL_PHRASES = frozenset({
    "stop", "cancel", "abort", "never mind", "nevermind", "stop that", "cancel task", "stop task",
})


@dataclass(slots=True)
class RouteDecision:
    category: IntentCategory
    intent: str
    requires_llm: bool
    summary: str
    steps: list[dict[str, Any]] = field(default_factory=list)


def _step(step_id: str, title: str, tool: str, params: dict[str, Any], risk: str = "low", verify_hint: str = "") -> dict[str, Any]:
    return {
        "id": step_id,
        "title": title,
        "tool": tool,
        "params": params,
        "risk": risk,
        "verify_hint": verify_hint,
        "status": "pending",
        "retries": 0,
        "result": None,
        "error": None,
    }


def route_command(
    instruction: str,
    context: dict[str, Any] | None = None,
    app_aliases: dict[str, str] | None = None,
) -> RouteDecision:
    """Classify any natural instruction, handling interruptions, follow-ups, aliases, and dynamic app launches."""
    raw = " ".join((instruction or "").strip().split())
    lower = raw.casefold().rstrip(".!?")
    ctx = context or {}
    aliases = {k.casefold(): v for k, v in (app_aliases or {}).items()}

    # 1. Immediate voice interruption / cancel commands
    if lower in CANCEL_PHRASES:
        return RouteDecision(
            category="control",
            intent="cancel",
            requires_llm=False,
            summary="Stopping active task immediately.",
            steps=[],
        )

    # 2. Context-aware follow-ups ("close it", "switch back", "open that", "do it again")
    if lower in {"close it", "close that", "close this"} and ctx.get("last_hwnd"):
        return RouteDecision(
            category="local_windows",
            intent="close_window",
            requires_llm=False,
            summary=f"Closing {ctx.get('last_app_name') or 'previous window'}.",
            steps=[_step("s1", f"Close {ctx.get('last_app_name') or 'window'}", "close_window", {"hwnd": int(ctx["last_hwnd"])}, "low", "Window closed")],
        )
    if lower in {"minimize it", "minimize that", "minimize this"} and ctx.get("last_hwnd"):
        return RouteDecision(
            category="local_windows",
            intent="minimize_window",
            requires_llm=False,
            summary=f"Minimizing {ctx.get('last_app_name') or 'window'}.",
            steps=[_step("s1", f"Minimize {ctx.get('last_app_name') or 'window'}", "set_window_state", {"hwnd": int(ctx["last_hwnd"]), "mode": "minimize"}, "low", "Window minimized")],
        )
    if lower in {"maximize it", "maximize that", "maximize this"} and ctx.get("last_hwnd"):
        return RouteDecision(
            category="local_windows",
            intent="maximize_window",
            requires_llm=False,
            summary=f"Maximizing {ctx.get('last_app_name') or 'window'}.",
            steps=[_step("s1", f"Maximize {ctx.get('last_app_name') or 'window'}", "set_window_state", {"hwnd": int(ctx["last_hwnd"]), "mode": "maximize"}, "low", "Window maximized")],
        )
    if lower in {"restore it", "unminimize it"} and ctx.get("last_hwnd"):
        return RouteDecision(
            category="local_windows",
            intent="restore_window",
            requires_llm=False,
            summary=f"Restoring {ctx.get('last_app_name') or 'window'}.",
            steps=[_step("s1", f"Restore {ctx.get('last_app_name') or 'window'}", "set_window_state", {"hwnd": int(ctx["last_hwnd"]), "mode": "restore"}, "low", "Window restored")],
        )
    # Ordinal selection from ambiguous app matches or recent file list ("open the second one", "open number 2")
    ordinals = {"first": 0, "1st": 0, "one": 0, "1": 0, "second": 1, "2nd": 1, "two": 1, "2": 1, "third": 2, "3rd": 2, "three": 2, "3": 2, "fourth": 3, "4th": 3, "4": 3}
    m_ord = re.match(r"^(?:open|launch|pick|choose|select)\s+(?:the\s+|number\s+|option\s+)?(first|second|third|fourth|1st|2nd|3rd|4th|one|two|three|1|2|3|4)(?:\s+one)?$", lower)
    if m_ord:
        idx = ordinals[m_ord.group(1)]
        if ctx.get("last_ambiguous_matches") and idx < len(ctx["last_ambiguous_matches"]):
            chosen = ctx["last_ambiguous_matches"][idx]
            return RouteDecision(
                category="local_windows",
                intent="open_app",
                requires_llm=False,
                summary=f"Opening {chosen['name']}.",
                steps=[_step("s1", f"Launch {chosen['name']}", "open_app", {"app": chosen["name"]}, "low", f"{chosen['name']} opens")],
            )
        if ctx.get("last_files") and idx < len(ctx["last_files"]):
            chosen_f = ctx["last_files"][idx]
            return RouteDecision(
                category="file_operation",
                intent="open_file",
                requires_llm=False,
                summary=f"Opening {chosen_f.get('name', 'file')}.",
                steps=[_step("s1", f"Open {chosen_f.get('name', 'file')}", "open_file", {"path": chosen_f["path"]}, "low", "File opens")],
            )
    # Safe system volume controls (Win32 media keys — zero shell execution)
    if lower in {"volume up", "turn up volume", "louder", "increase volume"}:
        return RouteDecision("local_windows", "system_volume", False, "Increasing system volume.", [_step("s1", "Volume up", "system_volume", {"action": "up"}, "low", "Volume increased")])
    if lower in {"volume down", "turn down volume", "quieter", "decrease volume", "lower volume"}:
        return RouteDecision("local_windows", "system_volume", False, "Decreasing system volume.", [_step("s1", "Volume down", "system_volume", {"action": "down"}, "low", "Volume decreased")])
    if lower in {"mute audio", "mute volume", "mute sound", "unmute audio", "unmute volume", "unmute sound"}:
        return RouteDecision("local_windows", "system_volume", False, "Toggling system audio mute.", [_step("s1", "Toggle mute", "system_volume", {"action": "mute"}, "low", "Mute toggled")])
    if lower in {"open that", "open it", "open the first one"} and ctx.get("last_files"):
        first_file = ctx["last_files"][0]
        return RouteDecision(
            category="file_operation",
            intent="open_file",
            requires_llm=False,
            summary=f"Opening {first_file.get('name', 'file')}.",
            steps=[_step("s1", f"Open {first_file.get('name', 'file')}", "open_file", {"path": first_file["path"]}, "low", "File opens")],
        )
    if lower in {"switch back", "go back", "previous window"} and ctx.get("prev_hwnd"):
        return RouteDecision(
            category="local_windows",
            intent="focus_window",
            requires_llm=False,
            summary="Switching back to the previous window.",
            steps=[_step("s1", "Switch back", "activate_hwnd", {"hwnd": int(ctx["prev_hwnd"])}, "low", "Window activated")],
        )
    if lower in {"repeat", "do it again", "run that again"} and ctx.get("last_instruction"):
        return route_command(str(ctx["last_instruction"]), context=None, app_aliases=aliases)

    is_compound = " and " in lower or " then " in lower or "," in raw

    # 3. Compound shortcut: "open chrome and search for <query>"
    m_chrome_search = re.match(
        r"^(?:open|launch)\s+(?:google\s+)?chrome\s+(?:and|then)\s+(?:search|google|look\s+up)(?:\s+the\s+web)?(?:\s+for)?\s+(.+)$",
        lower,
    )
    if m_chrome_search:
        query = m_chrome_search.group(1).strip()
        return RouteDecision(
            category="browser_navigation",
            intent="web_search",
            requires_llm=False,
            summary=f"Opening web search for “{query}” locally.",
            steps=[_step("s1", f"Search web for '{query}'", "open_url", {"url": f"https://www.google.com/search?q={quote_plus(query)}"}, "low", "Search results open")],
        )

    # 4. URL summarize / TinyFish
    url_match = re.search(r"(https?://\S+)", raw, flags=re.IGNORECASE)
    if url_match and any(kw in lower for kw in ("summarize", "summary", "read", "extract", "important")):
        target_url = url_match.group(1).rstrip(".,)")
        return RouteDecision(
            category="browser_automation",
            intent="summarize_url",
            requires_llm=True,
            summary=f"Summarizing {target_url}",
            steps=[_step("s1", f"Summarize {target_url}", "summarize_url", {"url": target_url}, "low", "Summary returned")],
        )
    if "tinyfish" in lower and url_match:
        target_url = url_match.group(1).rstrip(".,)")
        return RouteDecision(
            category="browser_automation",
            intent="tinyfish_automation",
            requires_llm=False,
            summary=f"Running TinyFish cloud browser workflow on {target_url}",
            steps=[_step("s1", f"TinyFish automate {target_url}", "tinyfish_run", {"url": target_url, "goal": raw}, "medium", "Cloud workflow completed")],
        )

    # 5. Screen understanding
    if any(kw in lower for kw in (
        "what is on my screen", "what's on my screen", "describe my screen", "describe the screen",
        "read my screen", "summarize the current webpage", "summarize current webpage", "summarize this page",
    )):
        return RouteDecision(
            category="screen_understanding",
            intent="describe_screen",
            requires_llm=True,
            summary="Analyzing current screen with Gemini vision (zero desktop actions).",
            steps=[_step("s1", "Analyze current desktop screen", "describe_screen", {"question": raw}, "low", "Description returned")],
        )

    # 6. File search (local, zero LLM)
    m_find = re.match(r"^(?:find|locate|search\s+for)\s+(?:my\s+)?(?:latest\s+|recent\s+)?(.+?)(?:\s+file)?$", lower)
    if m_find and not is_compound and not any(w in lower for w in ("web", "google", "online", "internet", "internships", "youtube")):
        query = m_find.group(1).strip()
        if any(kw in query for kw in ("resume", "cv", "pdf", "doc", "file", "report", "notes", "presentation", "slide", "spreadsheet")) or "." in query:
            return RouteDecision(
                category="file_operation",
                intent="find_files",
                requires_llm=False,
                summary=f"Searching Documents, Downloads, and Desktop for “{query}”.",
                steps=[_step("s1", f"Find files matching '{query}'", "find_files", {"query": query, "limit": 8}, "low", "Matching file list returned")],
            )

    # 7. Known folders (local, zero LLM)
    if not is_compound and re.match(r"^(?:open|show|go\s+to)\s+", lower):
        for folder_id, (label, keywords) in FOLDER_TRIGGERS.items():
            if any(kw in lower for kw in keywords):
                return RouteDecision(
                    category="file_operation",
                    intent="open_folder",
                    requires_llm=False,
                    summary=f"Opening your {label} folder.",
                    steps=[_step("s1", f"Open {label} folder", "open_folder", {"folder": folder_id}, "low", f"{label} opens in Explorer")],
                )

    # 8. Web search (local, zero LLM)
    m_search = re.match(r"^(?:search|google|look\s+up)(?:\s+(?:the\s+)?web|\s+online)?(?:\s+for)?\s+(.+)$", lower)
    if m_search and not is_compound:
        query = m_search.group(1).strip()
        return RouteDecision(
            category="browser_navigation",
            intent="web_search",
            requires_llm=False,
            summary=f"Searching the web for “{query}”.",
            steps=[_step("s1", f"Search web for '{query}'", "open_url", {"url": f"https://www.google.com/search?q={quote_plus(query)}"}, "low", "Search results open")],
        )

    # 9. Website shortcuts & direct URLs (local, zero LLM)
    if not is_compound and re.match(r"^(?:open|go\s+to|visit|launch)\s+", lower):
        if url_match:
            target_url = url_match.group(1).rstrip(".,)")
            return RouteDecision(
                category="browser_navigation",
                intent="open_url",
                requires_llm=False,
                summary=f"Opening {target_url}.",
                steps=[_step("s1", f"Open {target_url}", "open_url", {"url": target_url}, "low", "URL opens")],
            )
        for site_key, (label, site_url) in SITE_SHORTCUTS.items():
            if re.search(rf"\b{re.escape(site_key)}\b", lower):
                return RouteDecision(
                    category="browser_navigation",
                    intent="open_site",
                    requires_llm=False,
                    summary=f"Opening {label}.",
                    steps=[_step("s1", f"Open {label}", "open_url", {"url": site_url}, "low", f"{label} opens")],
                )

    # 10. Window state management by pronoun OR window/app name (local, zero LLM!)
    m_win_state = re.match(r"^(minimize|minimise|maximize|maximise|restore|unminimize)\s+(?:the\s+)?(.+?)(?:\s+window)?$", lower)
    if m_win_state and not is_compound:
        verb_raw = m_win_state.group(1)
        mode = "minimize" if verb_raw.startswith("minim") else ("maximize" if verb_raw.startswith("maxim") else "restore")
        target = m_win_state.group(2).strip()
        if target in {"it", "that", "this", "window", "current window", "active window"}:
            params = {"hwnd": int(ctx["last_hwnd"]), "mode": mode} if ctx.get("last_hwnd") else {"title": "", "mode": mode}
            label = ctx.get("last_app_name") or "active window"
        else:
            resolved = aliases.get(target, target)
            params = {"title": resolved, "mode": mode}
            label = resolved
        return RouteDecision(
            category="local_windows",
            intent=f"{mode}_window",
            requires_llm=False,
            summary=f"{mode.capitalize()}ing {label}.",
            steps=[_step("s1", f"{mode.capitalize()} {label}", "set_window_state", params, "low", f"Window {mode}d")],
        )

    # 10b. Direct local typing & scrolling (zero LLM!)
    m_type = re.match(r"^(?:type|write)\s+(.+)$", raw, flags=re.IGNORECASE)
    if m_type and not is_compound:
        text_val = m_type.group(1).strip().strip('"')
        if text_val:
            return RouteDecision(
                category="local_windows",
                intent="type_text",
                requires_llm=False,
                summary=f"Typing text locally into active window.",
                steps=[_step("s1", f"Type text ({len(text_val)} chars)", "type_text", {"text": text_val}, "low", "Text entered")],
            )
    if lower in {"scroll down", "page down"}:
        return RouteDecision("local_windows", "scroll", False, "Scrolling down.", [_step("s1", "Scroll down", "scroll", {"amount": -4}, "low", "Scrolled down")])
    if lower in {"scroll up", "page up"}:
        return RouteDecision("local_windows", "scroll", False, "Scrolling up.", [_step("s1", "Scroll up", "scroll", {"amount": 4}, "low", "Scrolled up")])

    # 10c. Close window by name (local, zero LLM)
    m_close = re.match(r"^close\s+(?:the\s+)?(.+)$", lower)
    if m_close and not is_compound:
        target = aliases.get(m_close.group(1).strip(), m_close.group(1).strip())
        return RouteDecision(
            category="local_windows",
            intent="close_window",
            requires_llm=False,
            summary=f"Closing window matching “{target}”.",
            steps=[_step("s1", f"Close '{target}'", "close_window", {"title": target}, "low", "Window closed")],
        )

    # 11. Window switching (local, zero LLM)
    m_switch = re.match(r"^(?:switch\s+to|focus|bring\s+up)\s+(?:the\s+)?(.+)$", lower)
    if m_switch and not is_compound:
        target = aliases.get(m_switch.group(1).strip(), m_switch.group(1).strip())
        return RouteDecision(
            category="local_windows",
            intent="focus_window",
            requires_llm=False,
            summary=f"Switching to “{target}”.",
            steps=[_step("s1", f"Focus '{target}'", "focus_window", {"title": target}, "low", "Window focused")],
        )

    # 12. Dynamic installed Windows app launch (uses DiscoveryRegistry — NO static catalog!)
    m_open = re.match(r"^(?:open|launch|start|run)\s+(?:the\s+)?(.+?)(?:\s+app|\s+application)?$", lower)
    if m_open and not is_compound:
        target = m_open.group(1).strip()
        resolved_alias = aliases.get(target, target)
        # Skip overly long / clearly non-app phrases so complex tasks still hit the planner.
        if 1 <= len(resolved_alias.split()) <= 4 and not any(w in resolved_alias for w in ("project", "backend", "frontend", "server", "email", "draft", "report")):
            return RouteDecision(
                category="local_windows",
                intent="open_app",
                requires_llm=False,
                summary=f"Resolving and launching “{resolved_alias}” via autonomous Windows discovery.",
                steps=[_step("s1", f"Launch {resolved_alias}", "open_app", {"app": resolved_alias}, "low", f"{resolved_alias} opens")],
            )

    # 13. General questions
    if lower.startswith(("what ", "why ", "how ", "who ", "when ", "where ", "explain ", "tell me ")) and not is_compound:
        return RouteDecision(
            category="general_question",
            intent="general_question",
            requires_llm=True,
            summary="Answering question via Gemini.",
            steps=[],
        )

    # 14. Multi-step complex task -> Gemini planner
    return RouteDecision(
        category="multi_step_task",
        intent="plan_and_execute",
        requires_llm=True,
        summary="Creating structured multi-step plan with Gemini.",
        steps=[],
    )
