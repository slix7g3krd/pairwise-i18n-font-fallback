"""多语言布局与双向文本回退工具箱。

纯标准库实现，结果确定、可 JSON 序列化。

六个核心能力：

* ``i18n_layout_measure``  —— 布局按文案实测宽度预留空间，不按源语言字符数猜。
* ``i18n_bidi_split``      —— 文本按 UAX#9 双向算法分段并给出视觉顺序。
* ``i18n_bundle_blocking`` —— 语言包按切换阻塞加载，激活成功后才返回。
* ``i18n_format_unify``    —— 日期/数字跟随界面语言，忽略设备区域。
* ``i18n_icon_mirror``     —— 图标随书写方向镜像（无方向语义的图标不镜像）。
* ``i18n_font_chain``      —— 字体按回退链逐字解析并记录实际命中者。

另提供面向工作流的 9 个入口：load / build / render / validate / metrics /
audit / fallback / determinism / replay。

所有函数都接受 ``workspace``（映射、JSON 串或 ``key=value`` 串）以及任意
关键字覆盖。缺少必需字段时使用内置演示场景，便于冒烟测试。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from html import escape as _html_escape
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "i18n_layout_measure",
    "i18n_bidi_split",
    "i18n_bundle_blocking",
    "i18n_format_unify",
    "i18n_icon_mirror",
    "i18n_font_chain",
    "load_i18n",
    "build_i18n",
    "render_i18n",
    "validate_i18n",
    "metrics_i18n",
    "audit_i18n",
    "fallback_i18n",
    "determinism_i18n",
    "replay_i18n",
]

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

_EMPTY_CC = frozenset({"​", "‌", "‍", "﻿"})


def _parse_workspace(workspace: Any) -> dict:
    """把 workspace 归一化成 dict。

    支持映射 / JSON 串 / ``key=value`` 串。标量（如冒烟测试里的 ``1``）
    视为空输入，从而使用演示默认值；其它无法识别的类型报 TypeError。
    """
    if workspace is None:
        return {}
    if isinstance(workspace, Mapping):
        return dict(workspace)
    if isinstance(workspace, (bytes, bytearray)):
        workspace = workspace.decode("utf-8")
    if isinstance(workspace, str):
        text = workspace.strip()
        if not text:
            return {}
        if text.startswith("{"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"workspace 不是合法 JSON: {exc}") from exc
            if not isinstance(data, dict):
                raise ValueError("workspace JSON 必须是对象")
            return data
        data = {}
        for part in re.split(r"[;\n]+", text):
            part = part.strip()
            if not part:
                continue
            if "=" not in part:
                raise ValueError(f"workspace 片段缺少 '=': {part!r}")
            key, value = part.split("=", 1)
            data[key.strip()] = value.strip()
        return data
    if isinstance(workspace, (int, float, bool)):
        return {}
    raise TypeError(f"不支持的 workspace 类型: {type(workspace).__name__}")


def _merge(workspace: Any, overrides: Mapping[str, Any]) -> dict:
    merged = _parse_workspace(workspace)
    for key, value in overrides.items():
        if value is not None:
            merged[key] = value
    return merged


def _first(data: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, Mapping):
        return [value]
    if isinstance(value, Sequence):
        return list(value)
    return [value]


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on", "是"}:
        return True
    if text in {"0", "false", "no", "n", "off", "否"}:
        return False
    raise ValueError(f"无法解析布尔值: {value!r}")


def _as_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{name} 必须是数值，收到 bool")
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 不是数值: {value!r}") from exc


def _char_width(ch: str) -> float:
    """以 em 为单位的字宽：CJK/全角 1.0，组合符 0，西文平均 0.55。"""
    code = ord(ch)
    if ch in _EMPTY_CC or code < 0x20:
        return 0.0
    if unicodedata.combining(ch):
        return 0.0
    if unicodedata.east_asian_width(ch) in {"W", "F"}:
        return 1.0
    return 0.55


def _default_advance(text: str) -> float:
    return sum(_char_width(ch) for ch in text)


def _sha256(obj: Any) -> str:
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_rtl_locale(locale: str) -> bool:
    lang = (locale or "").replace("_", "-").split("-")[0].lower()
    return lang in {"ar", "he", "fa", "ur", "yi", "ps", "sd", "ug", "dv", "ckb"}


def _locale_chain(locale: str) -> list[str]:
    locale = (locale or "en").replace("_", "-")
    parts = locale.split("-")
    chain = ["-".join(parts[:i]) for i in range(len(parts), 0, -1)]
    if locale not in chain:
        chain.insert(0, locale)
    return chain


# ---------------------------------------------------------------------------
# 1. 布局：按文案实测宽度
# ---------------------------------------------------------------------------

_DEFAULT_TEXTS = {
    "title": "Settle · Invoice 1234",
    "cta": "Continue",
}


def i18n_layout_measure(workspace: Any = None, **kwargs: Any) -> dict:
    """测量每个键在当前语言文案下的实际宽度，并给出按实测宽度预留的布局。

    workspace 字段:
        texts / catalog / messages: ``{key: text}`` 或
            ``[{"key":..., "text":...}, ...]`` 或 ``["key=text", ...]``；
            也接受单条 ``message``/``text``。
        font_size(px, 默认 14)、line_height(倍数, 默认 1.4)、letter_spacing(px, 0)
        em_px(每 em 像素数, 默认 font_size)、padding(px, 默认 0)
        min_width / min_height(px)、max_width(px, 可选 → 计算换行行数)
        advance: 可选可调用对象 ``f(text) -> em``（真实字体度量注入点）
        script_hint: ``"cjk"`` 时把西文字宽也视为 1.0 em
    """
    data = _merge(workspace, kwargs)
    font_size = _as_number(_first(data, "font_size", "fontSize", default=14), "font_size")
    em_px = _as_number(_first(data, "em_px", "emPx", default=font_size), "em_px")
    line_height = _as_number(_first(data, "line_height", "lineHeight", default=1.4), "line_height")
    letter_spacing = _as_number(
        _first(data, "letter_spacing", "letterSpacing", default=0), "letter_spacing"
    )
    padding = _as_number(_first(data, "padding", default=0), "padding")
    min_width = _as_number(_first(data, "min_width", "minWidth", default=0), "min_width")
    min_height = _as_number(_first(data, "min_height", "minHeight", default=0), "min_height")
    max_width = _first(data, "max_width", "maxWidth")
    max_width = None if max_width is None else _as_number(max_width, "max_width")
    advance = _first(data, "advance", "measure")
    if advance is not None and not callable(advance):
        raise TypeError("advance 必须是可调用对象 f(text) -> em")
    script_hint = str(_first(data, "script_hint", "scriptHint", default="")).lower()

    def measure_text(text: str) -> float:
        if advance is not None:
            return float(advance(text)) * em_px + letter_spacing * max(len(text) - 1, 0)
        if script_hint in {"cjk", "han", "zh", "ja", "ko"}:
            wide = sum(0.0 if _char_width(ch) == 0.0 else 1.0 for ch in text)
            return wide * em_px + letter_spacing * max(len(text) - 1, 0)
        return _default_advance(text) * em_px + letter_spacing * max(len(text) - 1, 0)

    raw = _first(data, "texts", "catalog", "messages")
    entries: list[tuple[str, str]] = []
    if raw is None and _first(data, "message", "text") is not None:
        entries.append(("message", str(_first(data, "message", "text"))))
    elif isinstance(raw, Mapping):
        entries = [(str(k), "" if v is None else str(v)) for k, v in raw.items()]
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, Mapping):
                key = _first(item, "key", "id")
                if key is None:
                    raise ValueError(f"文本条目缺少 key: {item!r}")
                text = _first(item, "text", "value", default="")
                entries.append((str(key), str(text)))
            elif isinstance(item, str) and "=" in item:
                key, text = item.split("=", 1)
                entries.append((key.strip(), text))
            elif isinstance(item, str):
                entries.append((item, item))
            else:
                raise TypeError(f"不支持的文本条目类型: {type(item).__name__}")
    elif isinstance(raw, str):
        entries = [("message", raw)]
    elif raw is None:
        entries = list(_DEFAULT_TEXTS.items())
    else:
        raise TypeError("texts/catalog 必须是映射、列表或字符串")

    if not entries:
        raise ValueError("没有可测量的文案（texts 为空）")

    measured = []
    for key, text in entries:
        width = measure_text(text)
        lines = 1
        if max_width is not None:
            usable = max(max_width - 2 * padding, 1e-9)
            lines = max(1, int(-(-width // usable)))  # 向上取整
            layout_width = min(width, max_width)
        else:
            layout_width = width
        layout_width = max(layout_width, min_width) + 2 * padding
        layout_height = max(lines * font_size * line_height, min_height) + 2 * padding
        measured.append(
            {
                "key": key,
                "text": text,
                "width_px": round(width, 3),
                "layout_width_px": round(layout_width, 3),
                "layout_height_px": round(layout_height, 3),
                "lines": lines,
                "font_size": font_size,
            }
        )

    widest = max(measured, key=lambda m: m["width_px"])
    tallest = max(measured, key=lambda m: m["layout_height_px"])
    return {
        "font_size": font_size,
        "em_px": em_px,
        "line_height": line_height,
        "measured": measured,
        "max_width_px": widest["width_px"],
        "min_layout_width_px": max(m["layout_width_px"] for m in measured),
        "min_layout_height_px": max(m["layout_height_px"] for m in measured),
        "overflowed": [
            m["key"] for m in measured if max_width is not None and m["width_px"] > max_width
        ],
        "by_key": {m["key"]: m for m in measured},
        "widest_key": widest["key"],
        "tallest_key": tallest["key"],
    }


# ---------------------------------------------------------------------------
# 2. 双向文本：UAX#9
# ---------------------------------------------------------------------------

_LRE, _RLE, _PDF = "\u202a", "\u202b", "\u202c"
_LRO, _RLO = "\u202d", "\u202e"
_LRI, _RLI, _FSI, _PDI = "\u2066", "\u2067", "\u2068", "\u2069"



def _bidi_class(ch: str) -> str:
    return unicodedata.bidirectional(ch) or "L"


def _base_direction(text: str, hint: str | None = None) -> str:
    """P2/P3：段落方向由首个强方向字符决定，跳过隔离段内容。"""
    if hint:
        hint = hint.lower()
        if hint in {"rtl", "r", "right"} or _is_rtl_locale(hint):
            return "rtl"
        if hint in {"ltr", "l", "left"}:
            return "ltr"
    matches = _match_isolates(text)
    i = 0
    n = len(text)
    while i < n:
        if i in matches:  # 隔离段起始符：整段内容不参与段落方向判定
            i = matches[i]
            if i < n:
                i += 1  # 跳过匹配的 PDI
            continue
        cls = _bidi_class(text[i])
        if cls == "L":
            return "ltr"
        if cls in {"R", "AL"}:
            return "rtl"
        i += 1
    # 无强方向字符：数字按 LTR，其余跟随段落默认；这里选 LTR。
    return "ltr"


# 成对括号（BD16 的常用子集）
# Bidi_Paired_Bracket \u5b50\u96c6\uff08UAX#9 BD16\uff09\u3002\u6ce8\u610f ``\u00ab\u00bb``/``\u2039\u203a`` \u867d\u53ef\u955c\u50cf\uff0c
# \u4f46\u5e76\u975e\u6210\u5bf9\u62ec\u53f7\uff0c\u4e0d\u53c2\u4e0e N0 \u89e3\u6790\u3002
_BRACKET_PAIRS = {
    "(": ")",
    "[": "]",
    "{": "}",
    "\u27e8": "\u27e9",
    "\u300c": "\u300d",
    "\u300e": "\u300f",
    "\uff08": "\uff09",
    "\uff3b": "\uff3d",
    "\uff5b": "\uff5d",
}
_CLOSING_BRACKETS = {v: k for k, v in _BRACKET_PAIRS.items()}


def _next_even(level: int) -> int:
    return level + 1 if level % 2 else level + 2


def _next_odd(level: int) -> int:
    return level + 1 if level % 2 == 0 else level + 2


def _match_isolates(text: str) -> dict[int, int]:
    """把 isolate 起始符映射到匹配的 PDI（未闭合的映射到文本末尾）。"""
    stack: list[int] = []
    matches: dict[int, int] = {}
    for i, ch in enumerate(text):
        if ch in {_LRI, _RLI, _FSI}:
            stack.append(i)
        elif ch == _PDI and stack:
            matches[stack.pop()] = i
    for remaining in stack:
        matches[remaining] = len(text)
    return matches


def _fsi_direction(text: str, start: int, end: int, base: str) -> str:
    """P2/P3：FSI 取内容中首个强方向字符。"""
    for ch in text[start:end]:
        cls = _bidi_class(ch)
        if cls == "L":
            return "ltr"
        if cls in {"R", "AL"}:
            return "rtl"
    return base


def _explicit_levels(text: str, base: str, matches: Mapping[int, int]):
    """规则 X1–X8：显式嵌入/覆盖/隔离。返回 (levels, types, removed)。"""
    base_level = 0 if base == "ltr" else 1
    n = len(text)
    levels = [base_level] * n
    types = [_bidi_class(ch) for ch in text]
    removed = [False] * n

    level, override = base_level, None
    # 每项: (前一层级, 前覆盖, 是否 isolate)
    stack: list[tuple[int, str | None, bool]] = []
    isolate_overflow = False

    for i, ch in enumerate(text):
        if ch in {_LRE, _RLE, _LRO, _RLO, _LRI, _RLI, _FSI, _PDI, _PDF}:
            if ch in {_LRE, _RLE, _LRO, _RLO}:
                new_level = _next_odd(level) if ch in {_RLE, _RLO} else _next_even(level)
                removed[i] = True
                types[i] = "BN"
                # 格式符自身取外层（压栈前）层级。
                levels[i] = level
                if new_level <= 125:
                    stack.append((level, override, False))
                    level = new_level
                    override = "R" if ch == _RLO else ("L" if ch == _LRO else None)
            elif ch in {_LRI, _RLI, _FSI}:
                rtl = ch == _RLI or (
                    ch == _FSI
                    and _fsi_direction(text, i + 1, matches.get(i, n), base) == "rtl"
                )
                new_level = _next_odd(level) if rtl else _next_even(level)
                removed[i] = True
                types[i] = "ON"
                # isolate 起始符属于外层序列，取压栈前层级。
                levels[i] = level
                if new_level <= 125:
                    stack.append((level, override, True))
                    level = new_level
                    override = None
                else:
                    isolate_overflow = True
            elif ch == _PDI:
                removed[i] = True
                types[i] = "ON"
                if isolate_overflow:
                    isolate_overflow = False
                else:
                    for depth in range(len(stack) - 1, -1, -1):
                        if stack[depth][2]:
                            level, override, _ = stack.pop(depth)
                            break
                # PDI 属于外层序列，取出栈后层级。
                levels[i] = level
            else:  # PDF
                removed[i] = True
                types[i] = "BN"
                # PDF 层级为所在嵌入的层级（出栈前）。
                levels[i] = level
                for depth in range(len(stack) - 1, -1, -1):
                    if not stack[depth][2]:
                        level, override, _ = stack.pop(depth)
                        break
        elif _bidi_class(ch) in {"B", "S"}:
            levels[i] = base_level
        else:
            levels[i] = level
            if override is not None:  # X6
                types[i] = override
    return levels, types, removed


def _sequences(text: str, matches: Mapping[int, int], levels: Sequence[int],
               removed: Sequence[bool], base: str) -> list[list[int]]:
    """BD13：拆成隔离运行序列；再按层级切成 level runs。"""
    sequences: list[list[int]] = []

    def walk(start: int, end: int) -> None:
        items: list[int] = []
        nested: list[tuple[int, int]] = []
        i = start
        while i < end:
            if i in matches:
                items.append(i)  # isolate 起始符留在外层（类型 ON）
                pdi = matches[i]
                nested.append((i + 1, pdi if pdi < end else end))
                if pdi < end:
                    items.append(pdi)  # PDI 也留在外层
                    i = pdi + 1
                else:
                    i = end
            else:
                if not removed[i]:
                    items.append(i)
                i += 1
        runs: list[list[int]] = []
        for idx in items:
            if runs and levels[runs[-1][-1]] == levels[idx]:
                runs[-1].append(idx)
            else:
                runs.append([idx])
        sequences.extend(runs)
        for inner_start, inner_end in nested:
            walk(inner_start, inner_end)

    walk(0, len(text))
    return sequences


def _prev_strong(types: Sequence[str], seq: Sequence[int], pos: int, sos: str) -> str:
    """序列内位置 pos 之前最近强方向字符的方向。

    N1/N0 规定数字（EN/AN）对相邻中性的影响等同于 R，因此这里一并映射。
    """
    for j in range(pos - 1, -1, -1):
        cls = types[seq[j]]
        if cls == "L":
            return "L"
        if cls in {"R", "AL", "EN", "AN"}:
            return "R"
    return sos


def _apply_w_rules(types: list[str], seq: Sequence[int], sos: str, eos: str) -> None:
    """W1–W7（作用于一条 level run，原地修改类型）。"""
    # W1: NSM 跟随前一类型
    prev = sos
    for idx in seq:
        if types[idx] == "NSM":
            types[idx] = prev
        else:
            prev = types[idx]

    # W2: 前一个强类型是 AL 的 EN → AN
    prev_strong = sos
    for idx in seq:
        cls = types[idx]
        if cls == "EN" and prev_strong == "AL":
            types[idx] = "AN"
        if cls in {"L", "R", "AL"}:
            prev_strong = cls

    # W3: AL → R
    for idx in seq:
        if types[idx] == "AL":
            types[idx] = "R"

    # W4: 数字后的 ES/CS
    for pos, idx in enumerate(seq):
        cls = types[idx]
        if cls == "ES":
            prev = types[seq[pos - 1]] if pos > 0 else sos
            nxt = types[seq[pos + 1]] if pos + 1 < len(seq) else eos
            if prev == "EN" and nxt == "EN":
                types[idx] = "EN"
        elif cls == "CS":
            prev = types[seq[pos - 1]] if pos > 0 else sos
            nxt = types[seq[pos + 1]] if pos + 1 < len(seq) else eos
            if prev == nxt and prev in {"EN", "AN"}:
                types[idx] = prev

    # W5: 与 EN 相邻的 ET 串 → EN
    pos = 0
    while pos < len(seq):
        if types[seq[pos]] != "ET":
            pos += 1
            continue
        start = pos
        while pos < len(seq) and types[seq[pos]] == "ET":
            pos += 1
        prev = types[seq[start - 1]] if start > 0 else sos
        nxt = types[seq[pos]] if pos < len(seq) else eos
        if prev == "EN" or nxt == "EN":
            for j in range(start, pos):
                types[seq[j]] = "EN"

    # W6: 剩余 ES/ET/CS → ON
    for idx in seq:
        if types[idx] in {"ES", "ET", "CS"}:
            types[idx] = "ON"

    # W7: 前一个强类型是 L 的 EN → L
    prev_strong = sos
    for idx in seq:
        cls = types[idx]
        if cls == "EN" and prev_strong == "L":
            types[idx] = "L"
        if cls in {"L", "R"}:
            prev_strong = cls


def _strong_for_n0(cls: str) -> str | None:
    """N0 视角下的强方向类型（数字按 R 处理，与 N1 一致）。"""
    if cls == "L":
        return "L"
    if cls in {"R", "AL", "EN", "AN"}:
        return "R"
    return None


def _apply_n0(text: str, types: list[str], seq: Sequence[int], sos: str, eos: str,
              embedding: str) -> None:
    """N0：成对括号解析（BD16）。

    对每对匹配括号，按 UAX#9 N0 的顺序判定：
    1. 括号内若**存在**与嵌入方向相同的强字符 → 括号取嵌入方向；
    2. 否则若存在相反方向的强字符：
       a. 若括号之前最近的强字符也是相反方向 → 取相反方向；
       b. 否则取嵌入方向。
    括号内没有强字符时保持原类型，交由 N1/N2 处理。括号后的 NSM 跟随括号。
    遍历结束后，仍未配对的括号同样按 N1/N2 处理（即留在中性序列里）。
    """
    pair_stack: list[tuple[str, int]] = []  # (开括号字符, 序列位置)
    for pos, idx in enumerate(seq):
        ch = text[idx]
        if ch in _BRACKET_PAIRS:
            pair_stack.append((ch, pos))
        elif ch in _CLOSING_BRACKETS:
            opener = _CLOSING_BRACKETS[ch]
            for depth in range(len(pair_stack) - 1, -1, -1):
                if pair_stack[depth][0] != opener:
                    continue
                _, open_pos = pair_stack.pop(depth)
                inner = [_strong_for_n0(types[seq[j]]) for j in range(open_pos + 1, pos)]
                inner_strong = [t for t in inner if t is not None]
                if not inner_strong:
                    continue
                if embedding in inner_strong:
                    resolved = embedding
                else:
                    opposite = "R" if embedding == "L" else "L"
                    before = _prev_strong(types, seq, open_pos, sos)
                    resolved = opposite if before == opposite else embedding
                types[seq[open_pos]] = resolved
                types[idx] = resolved
                j = pos + 1
                while j < len(seq) and types[seq[j]] == "NSM":
                    types[seq[j]] = resolved
                    j += 1
                break


def _apply_n_rules(types: list[str], seq: Sequence[int], sos: str, eos: str,
                   embedding: str) -> None:
    """N1/N2：中性字符解析。

    界面文案里的标点（``, / :``）夹在两种方向之间时跟随段落方向，
    不再随整段机械倒序。
    """
    def strong(cls: str) -> str | None:
        # N1：数字对相邻中性的影响等同于 R（EN/AN 均如此），
        # 数字自身的方向在 I1/I2 另行处理。
        if cls == "L":
            return "L"
        if cls in {"R", "EN", "AN"}:
            return "R"
        return None

    pos = 0
    while pos < len(seq):
        if strong(types[seq[pos]]) is not None:
            pos += 1
            continue
        start = pos
        while pos < len(seq) and strong(types[seq[pos]]) is None:
            pos += 1
        before = _prev_strong(types, seq, start, sos)
        after = strong(types[seq[pos]]) if pos < len(seq) else None
        if after is None:
            after = eos
        resolved = before if before == after else embedding
        for j in range(start, pos):
            if types[seq[j]] != "BN":
                types[seq[j]] = resolved


def _apply_i_rules(types: Sequence[str], levels: list[int], seq: Sequence[int]) -> None:
    """I1/I2：按已解析类型调整嵌入层级。"""
    for idx in seq:
        cls = types[idx]
        if levels[idx] % 2 == 0:  # I1
            if cls == "R":
                levels[idx] += 1
            elif cls in {"AN", "EN"}:
                levels[idx] += 2
        else:  # I2
            if cls in {"L", "EN", "AN"}:
                levels[idx] += 1


def _apply_l1(text: str, types: Sequence[str], levels: list[int], base_level: int) -> None:
    """L1：段分隔符 ``S``、段落分隔符 ``B`` 及其前的空白/控制符重置为段落层级。

    以字符的**原始**双向类别判断（W/N 规则会改写 ``types``，但 L1 仍按
    Unicode 原始属性处理）。``\\n``/``\\r`` 作为段落分隔，逐行处理行尾。
    """
    n = len(text)

    def is_reset(ch: str) -> bool:
        cls = _bidi_class(ch)
        return (
            cls in {"WS", "BN"}
            or ch in {_LRE, _RLE, _LRO, _RLO, _PDF, _LRI, _RLI, _FSI, _PDI}
        )

    # 每个分隔符（S/B 以及换行）都归段落层级，并回溯重置其前的空白。
    for i in range(n):
        ch = text[i]
        if _bidi_class(ch) in {"B", "S"} or ch in "\n\r":
            levels[i] = base_level
            j = i - 1
            while j >= 0 and is_reset(text[j]):
                levels[j] = base_level
                j -= 1


def _resolve(text: str, base: str):
    """执行 X/W/N/I/L1，返回 (levels, types, removed)。"""
    base_level = 0 if base == "ltr" else 1
    matches = _match_isolates(text)
    levels, types, removed = _explicit_levels(text, base, matches)
    for seq in _sequences(text, matches, levels, removed, base):
        if not seq:
            continue
        seq_level = levels[seq[0]]
        sos = "R" if max(seq_level, base_level) % 2 else "L"
        eos = sos
        embedding = "L" if seq_level % 2 == 0 else "R"
        _apply_w_rules(types, seq, sos, eos)
        _apply_n0(text, types, seq, sos, eos, embedding)
        _apply_n_rules(types, seq, sos, eos, embedding)
        _apply_i_rules(types, levels, seq)
    _apply_l1(text, types, levels, base_level)
    return levels, types, removed


def _build_runs(text: str, levels: Sequence[int], types: Sequence[str],
                removed: Sequence[bool]) -> list[dict]:
    runs: list[dict] = []
    current: list[int] = []

    def flush() -> None:
        if not current:
            return
        chunk = "".join(text[i] for i in current)
        level = levels[current[0]]
        ltr = sum(1 for i in current if types[i] == "L")
        rtl = sum(1 for i in current if types[i] == "R")
        numeric = sum(1 for i in current if types[i] in {"EN", "AN"})
        runs.append(
            {
                "text": chunk,
                "start": current[0],
                "end": current[-1] + 1,
                "dir": "ltr" if level % 2 == 0 else "rtl",
                "embedding_level": level,
                "numeric_chars": numeric,
                "ltr_chars": ltr,
                "rtl_chars": rtl,
                "neutral_chars": len(current) - ltr - rtl - numeric,
                "numeric_dir": "ltr" if numeric and not rtl else None,
            }
        )
        current.clear()

    for i in range(len(text)):
        if removed[i]:
            flush()
            continue
        if current and levels[current[-1]] == levels[i]:
            current.append(i)
        else:
            flush()
            current.append(i)
    flush()
    return runs


_MIRROR_PAIRS = {
    "(": ")",
    ")": "(",
    "[": "]",
    "]": "[",
    "{": "}",
    "}": "{",
    "<": ">",
    ">": "<",
    "«": "»",
    "»": "«",
    "‹": "›",
    "›": "‹",
    "⟨": "⟩",
    "⟩": "⟨",
}


def _mirror_char(ch: str) -> str:
    """L4：RTL 段中的镜像字符取反（仅用于视觉输出）。"""
    if ch in _MIRROR_PAIRS:
        return _MIRROR_PAIRS[ch]
    return ch


def _visual_order(levels: Sequence[int]) -> list[int]:
    """L2：按层级从最高到最低，反转每一段连续 ≥ 层级的区间。

    最低反转层级取最小的奇数层级；若整段都是偶数层级（没有 RTL 段），
    则无需任何反转。
    """
    order = list(range(len(levels)))
    if not order:
        return order
    odd_levels = [lvl for lvl in levels if lvl % 2 == 1]
    if not odd_levels:
        return order
    top = max(levels)
    bottom = min(odd_levels)
    for level in range(top, bottom - 1, -1):
        i = 0
        while i < len(order):
            if levels[i] >= level:
                j = i
                while j < len(order) and levels[j] >= level:
                    j += 1
                order[i:j] = reversed(order[i:j])
                i = j
            else:
                i += 1
    return order


def i18n_bidi_split(workspace: Any = None, **kwargs: Any) -> dict:
    """按 UAX#9 把文本分解成方向段。

    workspace 字段: ``text``（默认混合计费文案）、``dir``/``base_dir``/
    ``locale``（段落方向，可选 ``auto``/``ltr``/``rtl``）。

    ``runs`` 为逻辑顺序的片段；``visual_order`` 为 L2 重排后的片段索引，
    ``ordered_text`` 是按视觉顺序拼出的字符串。数字与标点作为独立中性/
    数字段解析，不会随整段倒序。
    """
    data = _merge(workspace, kwargs)
    text = _first(data, "text", "message", "content", default="Invoice 1234 \u2014 \u0627\u0644\u0645\u062c\u0645\u0648\u0639 5.0")
    text = str(text)
    raw_dir = str(_first(data, "dir", "base_dir", "baseDir", "direction", default="auto")).lower()
    locale = str(_first(data, "locale", "lang", default=""))
    if raw_dir in {"auto", "default", "ui", ""}:
        base = _base_direction(text, locale or None)
    elif raw_dir in {"ltr", "left", "l"}:
        base = "ltr"
    elif raw_dir in {"rtl", "right", "r"}:
        base = "rtl"
    else:
        raise ValueError(f"未知方向: {raw_dir!r}")

    levels, types, removed = _resolve(text, base)
    runs = _build_runs(text, levels, types, removed)
    order = _visual_order([r["embedding_level"] for r in runs])

    # 字符级 L2：RTL 段内部也要反转字形，数字段（level 更高且为偶数）
    # 保持自身从左到右的顺序。
    visible = [i for i in range(len(text)) if not removed[i]]
    char_levels = [levels[i] for i in visible]
    char_order = _visual_order(char_levels)
    ordered_chars = []
    for k in char_order:
        src = visible[k]
        ch = text[src]
        # L4：视觉顺序中处于奇数层级的镜像字符要翻转。
        if levels[src] % 2 == 1:
            ch = _mirror_char(ch)
        ordered_chars.append(ch)
    ordered_text = "".join(ordered_chars)

    return {
        "text": text,
        "base_dir": base,
        "direction": base,
        "runs": runs,
        "segments": runs,
        "ranges": [{"start": r["start"], "end": r["end"], "dir": r["dir"]} for r in runs],
        "visual_order": order,
        "char_order": [visible[k] for k in char_order],
        "ordered_text": ordered_text,
        "has_rtl": any(r["dir"] == "rtl" for r in runs),
        "has_mixed": len({r["dir"] for r in runs}) > 1,
        "numeric_ltr": base == "rtl" and any(r["numeric_chars"] for r in runs),
    }


# ---------------------------------------------------------------------------
# 3. 语言包：切换时阻塞加载
# ---------------------------------------------------------------------------

def _bundle_key(url: str) -> str:
    match = re.search(r"/([A-Za-z0-9_-]+)(?:\.[A-Za-z0-9]+)?$", url)
    return match.group(1) if match else url


def _load_bundle(loader: Any, url: str) -> dict:
    if not callable(loader):
        raise TypeError("loader 必须是可调用对象")
    bundle = loader(url)
    if bundle is None:
        raise RuntimeError(f"语言包加载失败（loader 返回 None）: {url}")
    if not isinstance(bundle, Mapping):
        raise TypeError(f"语言包必须是映射: {url}")
    return dict(bundle)


def i18n_bundle_blocking(workspace: Any = None, **kwargs: Any) -> dict:
    """构造阻塞式语言包加载计划，或对一个已发起的请求给出结果。

    workspace 字段:
        * 计划模式 —— ``bundle_urls``/``urls``（默认演示列表）、``locale``、
          ``previous_locale``、``loader``（可选 ``f(url)->bundle``）。
        * 请求模式 —— ``url`` + ``loader``/``request``。
        ``immediate``（默认 True）：切换函数同步等到全部语言包就绪。
    """
    data = _merge(workspace, kwargs)

    if _first(data, "request", "loader") is not None and _first(data, "url") is not None:
        loader = _first(data, "request", "loader")
        url = str(data["url"])
        bundle = _load_bundle(loader, url)
        return {
            "url": url,
            "locale": data.get("locale"),
            "key": _bundle_key(url),
            "ready": True,
            "pending": False,
            "blocking": True,
            "bundle": bundle,
            "messages": bundle,
            "size": len(bundle),
        }

    urls = [str(u) for u in _as_list(_first(data, "bundle_urls", "urls", "bundles"))]
    if not urls:
        locale = str(_first(data, "locale", "lang", default="ar"))
        urls = [f"/i18n/{part}.json" for part in _locale_chain(locale)]
    locale = str(_first(data, "locale", "lang", default=""))
    previous = _first(data, "previous_locale", "previousLocale", "from_locale")
    loader = _first(data, "loader", "request")
    immediate = _as_bool(_first(data, "immediate", "blocking", default=True), True)

    bundles: dict[str, dict] = {}
    if loader is not None:
        for url in urls:
            bundles[_bundle_key(url)] = _load_bundle(loader, url)

    keys = [_bundle_key(u) for u in urls]
    all_loaded = loader is not None and len(bundles) == len(urls)
    plan = {
        "mode": "blocking",
        "immediate": immediate,
        "locale": locale,
        "previous_locale": previous,
        "urls": urls,
        "keys": keys,
        "load": keys,
        "wait_for": keys,
        "switching": True,
        # 阻塞模式下，只有全部语言包就绪才把 ready 置真。
        "ready": bool(immediate and all_loaded),
        "blocking": True,
        "async": False,
        "pending": [k for k in keys if k not in bundles] if loader is not None else [],
        "sequence": [
            {"phase": "suspend-ui", "visible": False},
            {"phase": "load", "urls": urls},
            {"phase": "activate", "locale": locale},
            {"phase": "resume-ui", "visible": True},
        ],
    }
    if loader is not None:
        plan["bundles"] = bundles
        merged: dict = {}
        for bundle in bundles.values():
            merged.update(bundle)
        plan["messages"] = merged
        plan["size"] = len(merged)
    return plan


# ---------------------------------------------------------------------------
# 4. 格式化：跟随界面语言，不跟随设备区域
# ---------------------------------------------------------------------------

_DATE_PATTERNS = {
    "en": "M/d/yyyy",
    "en-GB": "dd/MM/yyyy",
    "en-AU": "d/M/yyyy",
    "en-CA": "yyyy-MM-dd",
    "fr": "dd/MM/yyyy",
    "de": "dd.MM.yyyy",
    "es": "d/M/yyyy",
    "it": "dd/MM/yyyy",
    "ru": "dd.MM.yyyy",
    "zh": "yyyy/M/d",
    "zh-CN": "yyyy/M/d",
    "zh-TW": "yyyy/M/d",
    "ja": "yyyy/M/d",
    "ko": "yyyy. M. d.",
    "ar": "d‏/M‏/yyyy",
    "he": "d.M.yyyy",
    "fa": "yyyy/M/d",
    "hi": "d/M/yyyy",
    "th": "d/M/yyyy",
    "pt": "dd/MM/yyyy",
    "nl": "dd-MM-yyyy",
    "pl": "dd.MM.yyyy",
    "tr": "dd.MM.yyyy",
    "id": "dd/MM/yyyy",
    "vi": "dd/MM/yyyy",
    "sv": "yyyy-MM-dd",
    "cs": "dd.MM.yyyy",
    "da": "dd-MM-yyyy",
    "fi": "d.M.yyyy",
    "no": "dd.MM.yyyy",
}
_NUMBER_SYMBOLS = {
    "en": (",", "."),
    "zh": (",", "."),
    "ja": (",", "."),
    "ko": (",", "."),
    "hi": (",", "."),
    "th": (",", "."),
    "de": (".", ","),
    "es": (".", ","),
    "it": (".", ","),
    "pt": (".", ","),
    "nl": (".", ","),
    "tr": (".", ","),
    "ru": (" ", ","),
    "pl": (" ", ","),
    "id": (".", ","),
    "vi": (".", ","),
    "fr": (" ", ","),
    "sv": (" ", ","),
    "cs": (" ", ","),
    "da": (".", ","),
    "fi": (" ", ","),
    "no": (" ", ","),
    "ar": ("٬", "٫"),
    "fa": ("٬", "٫"),
    "he": (",", "."),
    "ur": (",", "."),
}
_LATIN_DIGITS = "0123456789"
_ARABIC_INDIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"


def _num_symbols(locale: str) -> tuple[str, str]:
    lang = locale.split("-")[0].lower()
    return _NUMBER_SYMBOLS.get(lang, (",", "."))


def _apply_numbering(text: str, numbering_system: str) -> str:
    if numbering_system in {"arab", "arabic", "arab-ext", "arabic-indic"}:
        return text.translate(str.maketrans(_LATIN_DIGITS, _ARABIC_INDIC_DIGITS))
    return text


def _format_decimal(value: float, locale: str, decimals: int | None, grouping: bool) -> str:
    group, decimal = _num_symbols(locale)
    if decimals is not None:
        if decimals < 0:
            raise ValueError("decimals 不能为负")
        pattern = f"{value:,.{decimals}f}" if grouping else f"{value:.{decimals}f}"
    else:
        pattern = f"{value:,.3f}" if grouping else f"{value:.3f}"
        pattern = pattern.rstrip("0").rstrip(".")
    if grouping:
        pattern = pattern.replace(",", "\x00").replace(".", decimal).replace("\x00", group)
    else:
        pattern = pattern.replace(",", "")
    return pattern


def _format_date_parts(year: int, month: int, day: int, locale: str) -> str:
    lang = locale.split("-")[0].lower()
    fmt = _DATE_PATTERNS.get(locale, _DATE_PATTERNS.get(lang, _DATE_PATTERNS["en"]))
    values = {
        "yyyy": f"{year:04d}",
        "MM": f"{month:02d}",
        "M": str(month),
        "dd": f"{day:02d}",
        "d": str(day),
    }
    out = fmt
    for token in ("yyyy", "MM", "M", "dd", "d"):
        out = out.replace(token, values[token])
    return out


def _parse_iso_date(value: str) -> tuple[int, int, int] | None:
    match = re.match(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})", value)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _date_order(text: str, parts: tuple[int, int, int]) -> str:
    """从格式化结果中推断年月日的先后（仅用于自检/日志）。"""
    positions = []
    for token, value in zip(("y", "m", "d"), parts):
        match = re.search(rf"(?<!\d){value:02d}(?!\d)", text) or re.search(
            rf"(?<!\d){value}(?!\d)", text
        )
        if match:
            positions.append((match.start(), token))
    if len(positions) < 3:
        return ""
    return "".join(token for _, token in sorted(positions))


def i18n_format_unify(workspace: Any = None, **kwargs: Any) -> dict:
    """按界面语言统一格式化日期与数字，设备区域不参与。

    workspace 字段:
        ``locale``/``ui_locale``（界面语言）、``device_locale``/``region``
        （设备区域，仅记录，不参与格式化）、``number``/``value``、
        ``date``（ISO 字符串或 ``[y, m, d]``）、``decimals``、``grouping``
        （默认 True）、``numbering_system``（``latn`` 默认 / ``arab``）、
        ``symbols``（``{"group":..., "decimal":...}`` 覆盖）。
    """
    data = _merge(workspace, kwargs)
    locale = _first(data, "locale", "ui_locale", "uiLocale", "lang", default="en")
    if not isinstance(locale, (str, bytes)):
        raise TypeError("locale 必须是字符串")
    locale = str(locale).replace("_", "-") or "en"
    device_locale = _first(data, "device_locale", "deviceLocale", "region")
    decimals_raw = _first(data, "decimals", "decimal_places", "fraction_digits")
    decimals = None if decimals_raw is None else int(_as_number(decimals_raw, "decimals"))
    grouping = _as_bool(_first(data, "grouping", "group", default=True), True)
    numbering = str(_first(data, "numbering_system", "numbering", default="latn")).lower()
    if numbering not in {"latn", "arab", "arabic", "arab-ext", "arabic-indic"}:
        raise ValueError(f"未知 numbering_system: {numbering!r}")
    symbols = _first(data, "symbols")
    if symbols is not None and not isinstance(symbols, Mapping):
        raise TypeError("symbols 必须是映射")

    number_value = _first(data, "number", "value", "amount")
    date_value = _first(data, "date", "date_value", "iso_date")
    if number_value is None and date_value is None:
        number_value = 1234.5  # 演示默认
        date_value = "2026-12-02"

    result: dict[str, Any] = {
        "locale": locale,
        "device_locale": device_locale,
        "device_ignored": device_locale is not None
        and str(device_locale).replace("_", "-") != locale,
        "rtl": _is_rtl_locale(locale),
        "date_order": None,
        "formatted": {},
        "values": {},
    }

    if number_value is not None:
        num = _as_number(number_value, "number")
        text = _format_decimal(num, locale, decimals, grouping)
        if symbols:
            sym = {"group": ",", "decimal": "."}
            sym.update({str(k): str(v) for k, v in symbols.items()})
            text = (
                text.replace(",", "\x00").replace(".", sym["decimal"]).replace("\x00", sym["group"])
            )
        text = _apply_numbering(text, numbering)
        result["formatted"]["number"] = text
        result["values"]["number"] = num
        result["number"] = text

    if date_value is not None:
        if isinstance(date_value, (list, tuple)) and len(date_value) == 3:
            parts = tuple(int(x) for x in date_value)
        elif isinstance(date_value, str):
            parsed = _parse_iso_date(date_value)
            if parsed is None:
                raise ValueError(f"日期必须是 ISO (YYYY-MM-DD): {date_value!r}")
            parts = parsed
        else:
            raise TypeError("date 必须是 ISO 字符串或 [y, m, d]")
        text = _format_date_parts(*parts, locale)
        if symbols:
            sym = {"group": ",", "decimal": "."}
            sym.update({str(k): str(v) for k, v in symbols.items()})
            text = text.replace("/", str(sym["decimal"]))
        text = _apply_numbering(text, numbering)
        result["formatted"]["date"] = text
        result["values"]["date"] = list(parts)
        result["date"] = text
        result["date_order"] = _date_order(text, parts)

    result["fingerprint"] = _sha256({"locale": locale, "formatted": result["formatted"]})
    return result


# ---------------------------------------------------------------------------
# 5. 图标：按方向镜像
# ---------------------------------------------------------------------------

_DIRECTIONAL_ICONS = frozenset(
    {
        "arrow_back",
        "arrow_forward",
        "arrow_left",
        "arrow_right",
        "arrow_back_ios",
        "arrow_forward_ios",
        "arrow_left_alt",
        "arrow_right_alt",
        "chevron_left",
        "chevron_right",
        "caret_left",
        "caret_right",
        "navigate_before",
        "navigate_next",
        "back",
        "forward",
        "next",
        "previous",
        "undo",
        "redo",
        "reply",
        "reply_all",
        "share",
        "send",
        "logout",
        "login",
        "indent_increase",
        "indent_decrease",
        "format_indent_increase",
        "format_indent_decrease",
        "keyboard_tab",
        "text_align_left",
        "text_align_right",
        "sort",
        "label",
        "trending_flat",
        "format_list_bulleted",
        "format_list_numbered",
    }
)
_NO_MIRROR_SUFFIXES = ("_no_mirror", "_nomirror", "-no-mirror", "-unmirrored")


def _mirror_svg(svg: str) -> str:
    """在 SVG 最外层套一层水平镜像变换。"""
    match = re.search(r"<svg\b([^>]*)>", svg)
    if not match:
        raise ValueError("不是合法的 SVG")
    attrs = match.group(1)
    if "transform=" in attrs:
        raise ValueError("SVG 根节点已带 transform，请先归一化")
    x, width = 0.0, 24.0
    vb = re.search(r'viewBox\s*=\s*["\']([^"\']+)["\']', attrs)
    if vb:
        try:
            values = [float(v) for v in re.split(r"[,\s]+", vb.group(1).strip())]
            x, width = values[0], values[2]
        except (ValueError, IndexError):
            x, width = 0.0, 24.0
    else:
        size = re.search(r'width\s*=\s*["\']([\d.]+)', attrs)
        if size:
            try:
                width = float(size.group(1))
            except ValueError:
                width = 24.0
    transform = f"translate({2 * x + width:g},0) scale(-1,1)"
    closing = "</svg>"
    idx = svg.rfind(closing)
    body = svg[match.end():idx] if idx != -1 else svg[match.end():]
    return f'<svg{attrs}><g transform="{transform}">{body}</g>{closing}'


def i18n_icon_mirror(workspace: Any = None, **kwargs: Any) -> dict:
    """按书写方向决定图标是否需要水平镜像。

    workspace 字段: ``icon``（默认 ``arrow_back``）、``dir``/``locale``、
    ``svg``（可选，返回镜像后的 SVG）、``mirror``（显式布尔覆盖）。

    方向语义图标（返回、前进、撤销等）在 RTL 下镜像；播放、时钟、徽标等
    无方向语义图标不镜像。
    """
    data = _merge(workspace, kwargs)
    icon = _first(data, "icon", "name", default="arrow_back")
    icon = str(icon)
    raw_dir = _first(data, "dir", "direction")
    locale = str(_first(data, "locale", "lang", default=""))
    if raw_dir is None:
        direction = "rtl" if _is_rtl_locale(locale) else "ltr"
    else:
        direction = str(raw_dir).lower()
        if direction in {"auto", "default", ""}:
            direction = "rtl" if _is_rtl_locale(locale) else "ltr"
        elif direction in {"right", "r"}:
            direction = "rtl"
        elif direction in {"left", "l"}:
            direction = "ltr"
        if direction not in {"ltr", "rtl"}:
            raise ValueError(f"未知方向: {raw_dir!r}")

    forced = _first(data, "mirror", "should_mirror")
    base_name = re.sub(r"_(mirrored|no_mirror|nomirror)$", "", icon)
    if forced is not None:
        should_mirror = _as_bool(forced)
    else:
        # 只有明确属于方向语义的图标的才镜像；``play_arrow`` 等虽然带
        # ``arrow`` 后缀，但表达的是“播放”而非“方向”，不镜像。
        directional = base_name in _DIRECTIONAL_ICONS
        no_mirror = base_name.endswith(_NO_MIRROR_SUFFIXES)
        should_mirror = directional and not no_mirror and direction == "rtl"

    svg = _first(data, "svg")
    mirrored_svg = None
    if svg is not None:
        mirrored_svg = _mirror_svg(str(svg)) if should_mirror else str(svg)
    return {
        "icon": icon,
        "dir": direction,
        "direction": direction,
        "mirror": should_mirror,
        "should_mirror": should_mirror,
        "transform": "scaleX(-1)" if should_mirror else "none",
        "svg": mirrored_svg,
        "mirrored_svg": mirrored_svg,
    }


# ---------------------------------------------------------------------------
# 6. 字体：按回退链顺序解析
# ---------------------------------------------------------------------------

_LATIN_DIGIT_CHARS = set("0123456789")
_ARABIC_DIGIT_CHARS = set("٠١٢٣٤٥٦٧٨٩")
_EXT_ARABIC_DIGIT_CHARS = set("\U00010e60\U00010e61\U00010e62\U00010e63\U00010e64")


def _script_of(ch: str) -> str:
    """粗略判断字符所属文字系统，用于回退链选择。"""
    code = ord(ch)
    if ch in " \t\r\n" or unicodedata.combining(ch):
        return "inherited"
    if ch in _LATIN_DIGIT_CHARS:
        return "latin"
    if ch in _ARABIC_DIGIT_CHARS or ch in _EXT_ARABIC_DIGIT_CHARS:
        return "arabic"
    if 0x0041 <= code <= 0x024F:
        return "latin"
    if 0x0370 <= code <= 0x03FF or 0x1F00 <= code <= 0x1FFF:
        return "greek"
    if 0x0400 <= code <= 0x04FF:
        return "cyrillic"
    if 0x0590 <= code <= 0x05FF:
        return "hebrew"
    if 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F or 0x08A0 <= code <= 0x08FF:
        return "arabic"
    if 0x0900 <= code <= 0x097F:
        return "devanagari"
    if 0x0E00 <= code <= 0x0E7F:
        return "thai"
    if 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F or 0xAC00 <= code <= 0xD7AF:
        return "korean"
    if 0x3040 <= code <= 0x30FF:
        return "japanese"
    if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF:
        return "han"
    if 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFFEF:
        return "han"
    if 0x1F000 <= code <= 0x1FAFF:
        return "emoji"
    return "other"


def _font_name_and_meta(item: Any) -> tuple[str, dict | None]:
    if isinstance(item, Mapping):
        name = _first(item, "name", "family", "font")
        if name is None:
            raise ValueError(f"字体条目缺少 name: {item!r}")
        return str(name), dict(item)
    text = str(item).strip()
    if not text:
        raise ValueError("字体族不能为空")
    return text, None


def _font_covers(meta: Mapping[str, Any] | None, ch: str) -> bool:
    if meta is None:  # 纯字体名：视为覆盖所有文字系统
        return True
    scripts = {str(s).lower() for s in _as_list(_first(meta, "scripts", "script"))}
    ranges = _as_list(_first(meta, "ranges", "range"))
    script = _script_of(ch)
    if ranges:
        for item in ranges:
            lo = hi = None
            if isinstance(item, str) and "-" in item:
                left, right = item.split("-", 1)
                try:
                    lo, hi = int(left, 0), int(right, 0)
                except ValueError:
                    continue
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                lo, hi = int(item[0]), int(item[1])
            if lo is not None and lo <= ord(ch) <= hi:
                if not scripts or script in scripts or "common" in scripts:
                    return True
    if not scripts and not ranges:
        return True  # 只写了 name 的条目同样视为通用字体
    if script == "inherited":
        return bool(scripts & {"latin", "common", "cyrillic", "greek", "han", "arabic"})
    if script == "latin":
        return "latin" in scripts or "common" in scripts
    return script in scripts or "common" in scripts


def i18n_font_chain(workspace: Any = None, **kwargs: Any) -> dict:
    """按回退链顺序为文本中的每个字符解析字体，并报告实际命中者。

    workspace 字段:
        ``fonts``：字体链，每项为字体名或
          ``{"name":..., "scripts":[...], "ranges":["0x0600-0x06FF"]}``；
          也可以是逗号分隔的 ``font_family`` 字符串。
        ``text``（默认中英阿混排）、``fallback``（追加到链尾）。
    """
    data = _merge(workspace, kwargs)
    text = _first(data, "text", "message", "content", default="Hello 世界 مرحبا 123")
    text = str(text)
    fonts = _first(data, "fonts", "font_chain", "fontChain", "font_family", "fontFamily")
    if fonts is None:
        fonts = [
            {"name": "Inter", "scripts": ["latin"]},
            {"name": "Noto Sans Arabic", "scripts": ["arabic"]},
            {"name": "Noto Sans CJK", "scripts": ["han", "japanese", "korean"]},
            {"name": "Noto Sans Symbols", "scripts": ["common"]},
        ]
    chain = _as_list(fonts)
    fallback = _first(data, "fallback", "fallbacks")
    if fallback is not None:
        chain.extend(_as_list(fallback))
    if not chain:
        raise ValueError("字体链为空")

    resolved_fonts: list[tuple[str, dict | None]] = []
    seen: set[str] = set()
    for item in chain:
        name, meta = _font_name_and_meta(item)
        if name not in seen:
            seen.add(name)
            resolved_fonts.append((name, meta))
    names = [name for name, _ in resolved_fonts]

    per_char: list[dict] = []
    missing: list[dict] = []
    counts: dict[str, int] = {}
    for index, ch in enumerate(text):
        hit = None
        hit_index = None
        for idx, (name, meta) in enumerate(resolved_fonts):
            if _font_covers(meta, ch):
                hit, hit_index = name, idx
                break
        if hit is None:
            record = {"index": index, "char": ch, "script": _script_of(ch), "font": None}
            missing.append(record)
            per_char.append(record)
            continue
        counts[hit] = counts.get(hit, 0) + 1
        per_char.append(
            {
                "index": index,
                "char": ch,
                "script": _script_of(ch),
                "font": hit,
                "chain_index": hit_index,
            }
        )

    scripts = sorted({_script_of(ch) for ch in text} - {"inherited", "other", ""})
    return {
        "text": text,
        "chain": names,
        "fallback_order": names,
        "resolved": per_char,
        "by_char": per_char,
        "fonts_used": [name for name in names if name in counts],
        "counts": counts,
        "scripts": scripts,
        "missing": missing,
        "missing_scripts": sorted({m["script"] for m in missing}),
        "complete": not missing,
    }


# ---------------------------------------------------------------------------
# 工作流入口
# ---------------------------------------------------------------------------

def load_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """加载语言包并返回可渲染的上下文。

    字段: ``bundles``/``messages``（映射或 ``{locale: {key: text}}``）、
    ``locale``、``fallback_locale``（默认 en）、``urls`` + ``loader``。
    """
    data = _merge(workspace, kwargs)
    locale = str(_first(data, "locale", "lang", default="en"))
    fallback_locale = str(
        _first(data, "fallback_locale", "default_locale", "defaultLocale", default="en")
    )
    bundles = _first(data, "bundles", "messages")
    if bundles is None:
        urls = _as_list(_first(data, "urls", "bundle_urls"))
        loader = _first(data, "loader")
        if urls and loader is not None:
            bundles = {}
            for url in urls:
                bundles.update(_load_bundle(loader, url))
        else:
            bundles = {}
    if not isinstance(bundles, Mapping):
        raise TypeError("bundles/messages 必须是映射")

    if bundles and all(isinstance(v, Mapping) for v in bundles.values()):
        messages = dict(bundles.get(locale, {}))
        messages = {**{str(k): str(v) for k, v in bundles.get(fallback_locale, {}).items()},
                    **{str(k): str(v) for k, v in messages.items()}}
    else:
        messages = {str(k): str(v) for k, v in bundles.items()}

    return {
        "locale": locale,
        "fallback_locale": fallback_locale,
        "messages": messages,
        "keys": sorted(messages),
        "count": len(messages),
        "loaded": True,
        "missing_keys": [],
    }


def build_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """用文案 + 容器约束构建一次完整布局。

    字段: ``texts``、``locale``、``container_width``/``width``、
    ``container_height``/``height``、``icon``/``svg``。
    """
    data = _merge(workspace, kwargs)
    locale = str(_first(data, "locale", "lang", default="en"))
    texts = _first(data, "texts", "catalog", "messages")
    layout_args = dict(data)
    if texts is not None:
        layout_args["texts"] = texts
    layout = i18n_layout_measure(layout_args)

    container_width = _first(data, "container_width", "containerWidth", "max_width", "width")
    container_height = _first(data, "container_height", "containerHeight", "height")
    if container_width is not None:
        container_width = _as_number(container_width, "container_width")
    if container_height is not None:
        container_height = _as_number(container_height, "container_height")

    fits = True
    overflow_keys: list[str] = []
    if container_width is not None:
        for item in layout["measured"]:
            if item["layout_width_px"] > container_width + 1e-9:
                fits = False
                overflow_keys.append(item["key"])
    if container_height is not None and layout["min_layout_height_px"] > container_height + 1e-9:
        fits = False

    result: dict[str, Any] = {
        "locale": locale,
        "layout": layout,
        "container": {"width": container_width, "height": container_height},
        "fits": fits,
        "overflow": overflow_keys,
        "overflowed": overflow_keys,
    }
    if _first(data, "icon") is not None:
        result["icon"] = i18n_icon_mirror(data)
    return result


def _render_runs_html(runs: Iterable[Mapping[str, Any]]) -> str:
    return "".join(
        f'<span dir="{run["dir"]}" class="bidi-{run["embedding_level"]}">'
        f"{_html_escape(str(run['text']))}</span>"
        for run in runs
    )


def render_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """按语言取文案并渲染：返回可视片段、文本方向与实测尺寸。

    字段: ``bundle``/``messages``、``key``（默认 ``title``）、``locale``、
    ``dir``、``fallback_text``，以及透传给布局的字体参数。
    """
    data = _merge(workspace, kwargs)
    messages = _first(data, "bundle", "messages", "catalog")
    if messages is None:
        messages = dict(_DEFAULT_TEXTS)
    if not isinstance(messages, Mapping):
        raise TypeError("bundle/messages 必须是映射")
    key = str(_first(data, "key", "id", default="title"))
    missing = key not in messages
    text = messages.get(key)
    if text is None:
        text = _first(data, "fallback_text", "default_text", default=key)
    text = str(text)

    locale = str(_first(data, "locale", "lang", default="en"))
    bidi = i18n_bidi_split({**data, "text": text, "locale": locale})
    layout_keys = {
        "font_size",
        "em_px",
        "line_height",
        "letter_spacing",
        "padding",
        "min_width",
        "min_height",
        "max_width",
        "advance",
        "script_hint",
    }
    measure = i18n_layout_measure(
        {"texts": {key: text}, **{k: v for k, v in data.items() if k in layout_keys}}
    )
    item = measure["by_key"][key]
    return {
        "key": key,
        "text": text,
        "locale": locale,
        "missing": missing,
        "runs": bidi["runs"],
        "visual_order": bidi["visual_order"],
        "ordered_text": bidi["ordered_text"],
        "dir": bidi["base_dir"],
        "layout": item,
        "width_px": item["layout_width_px"],
        "height_px": item["layout_height_px"],
        "html": _render_runs_html(bidi["runs"]),
    }


def _is_rtl_char(ch: str) -> bool:
    return _bidi_class(ch) in {"R", "AL"}


def validate_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """校验文案完整性/占位符/方向标记，返回问题列表与是否通过。

    字段: ``messages``/``bundle``、``reference``（基准语言包）、``locale``。
    """
    data = _merge(workspace, kwargs)
    messages = _first(data, "messages", "bundle", "catalog")
    if messages is None:
        messages = {
            "title": "Settle · Invoice {count}",
            "cta": "Continue",
        }
    if not isinstance(messages, Mapping):
        raise TypeError("messages 必须是映射")
    reference = _first(data, "reference", "base_messages", "baseMessages")
    if reference is not None and not isinstance(reference, Mapping):
        raise TypeError("reference 必须是映射")
    locale = str(_first(data, "locale", "lang", default=""))

    errors: list[str] = []
    warnings: list[str] = []

    if reference is not None:
        for key in reference:
            if key not in messages:
                errors.append(f"缺失键: {key}")
        for key in messages:
            if key not in reference:
                warnings.append(f"多余键: {key}")
        for key in set(reference) & set(messages):
            ref_ph = set(re.findall(r"\{(\w+)\}", str(reference[key])))
            cur_ph = set(re.findall(r"\{(\w+)\}", str(messages[key])))
            if ref_ph != cur_ph:
                errors.append(f"占位符不一致: {key} ({sorted(ref_ph)} != {sorted(cur_ph)})")

    if not messages:
        errors.append("语言包为空")

    for key, value in messages.items():
        text = "" if value is None else str(value)
        if str(key).count("{") != str(key).count("}"):
            errors.append(f"键名括号不平衡: {key}")
        if not text and str(key).strip():
            warnings.append(f"空文案: {key}")
        if text:
            cls = _bidi_class(text[0])
            if cls in {"BN", "B"}:
                warnings.append(f"文案以控制符开头: {key}")

    if _is_rtl_locale(locale):
        for key, value in messages.items():
            if isinstance(value, str) and value and not any(_is_rtl_char(ch) for ch in value):
                warnings.append(f"{locale} 文案不含 RTL 字符: {key}")

    return {
        "locale": locale,
        "valid": not errors,
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checked": len(messages),
        "keys": sorted(str(k) for k in messages),
    }


def metrics_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """汇总布局/双向/字体三个维度的度量指标。

    字段: ``texts``（默认演示文案）、``locale``、``fonts``、``container_width``。
    """
    data = _merge(workspace, kwargs)
    texts = _first(data, "texts", "catalog", "messages")
    if texts is None:
        items = dict(_DEFAULT_TEXTS)
    elif isinstance(texts, Mapping):
        items = {str(k): "" if v is None else str(v) for k, v in texts.items()}
    elif isinstance(texts, str):
        items = {"message": texts}
    else:
        items = {
            str(entry.get("key", i)): str(entry.get("text", ""))
            for i, entry in enumerate(_as_list(texts))
            if isinstance(entry, Mapping)
        }
    if not items:
        raise ValueError("没有可度量的文案")

    locale = str(_first(data, "locale", "lang", default="en"))
    layout = i18n_layout_measure({**data, "texts": items})
    bidi = {key: i18n_bidi_split({"text": text, "locale": locale}) for key, text in items.items()}
    result: dict[str, Any] = {
        "locale": locale,
        "layout": layout,
        "max_width_px": layout["max_width_px"],
        "min_layout_width_px": layout["min_layout_width_px"],
        "min_layout_height_px": layout["min_layout_height_px"],
        "bidi": bidi,
        "rtl_keys": sorted(key for key, info in bidi.items() if info["has_rtl"]),
        "mixed_keys": sorted(key for key, info in bidi.items() if info["has_mixed"]),
        "counts": {
            "keys": len(items),
            "rtl": sum(1 for info in bidi.values() if info["has_rtl"]),
            "mixed": sum(1 for info in bidi.values() if info["has_mixed"]),
        },
    }
    if _first(data, "fonts") is not None:
        result["font"] = i18n_font_chain({**data, "text": "".join(items.values())})
    if _first(data, "container_width", "width") is not None:
        width = _as_number(_first(data, "container_width", "width"), "width")
        result["overflow"] = [
            m["key"] for m in layout["measured"] if m["layout_width_px"] > width + 1e-9
        ]
    result["fingerprint"] = _sha256({"layout": layout["measured"], "bidi": bidi})
    return result


def audit_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """审计一次界面切换是否满足全部规则。

    字段: ``messages``/``bundles``、``texts``、``locale``、``device_locale``、
    ``number``/``date``、``fonts`` + ``text``、``icons``、``urls`` + ``loader``。
    串联各层并汇总 ``violations``。
    """
    data = _merge(workspace, kwargs)
    locale = str(_first(data, "locale", "lang", default="en"))
    device_locale = _first(data, "device_locale", "deviceLocale", "region")
    violations: list[str] = []
    checks: dict[str, Any] = {}

    messages = _first(data, "messages", "bundles", "bundle", "catalog")
    if messages is not None:
        if not isinstance(messages, Mapping):
            raise TypeError("messages/bundles 必须是映射")
        validation = validate_i18n({"messages": messages, "locale": locale})
        checks["validate"] = validation
        violations.extend(validation["errors"])

    texts = _first(data, "texts")
    if texts is not None:
        layout = i18n_layout_measure({**data, "texts": texts})
        checks["layout"] = layout
        container = _first(data, "container_width", "width", "max_width")
        if container is not None:
            limit = _as_number(container, "container_width")
            for item in layout["measured"]:
                if item["layout_width_px"] > limit + 1e-9:
                    violations.append(
                        f"文案超出容器宽度: {item['key']} "
                        f"({item['layout_width_px']}px > {limit}px)"
                    )

    number = _first(data, "number", "value")
    date = _first(data, "date")
    if number is not None or date is not None:
        formatted = i18n_format_unify(
            {"locale": locale, "device_locale": device_locale, "number": number, "date": date}
        )
        checks["format"] = formatted
        if device_locale is not None and str(device_locale).replace("_", "-") != locale:
            device_lang = str(device_locale).replace("_", "-").split("-")[0]
            if device_lang != locale.split("-")[0]:
                device_formatted = i18n_format_unify(
                    {"locale": str(device_locale).replace("_", "-"), "number": number, "date": date}
                )
                checks["device_format"] = device_formatted
                if formatted["formatted"] == device_formatted["formatted"]:
                    violations.append("界面语言与设备区域格式未区分")

    if _first(data, "fonts") is not None and _first(data, "text") is not None:
        font = i18n_font_chain({**data, "text": data["text"]})
        checks["font"] = font
        if font["missing"]:
            violations.append("字体回退链缺少字形: " + ", ".join(font["missing_scripts"]))

    if _first(data, "icons") is not None:
        checks["icons"] = [
            i18n_icon_mirror({**data, "icon": icon}) for icon in _as_list(data["icons"])
        ]

    if _first(data, "bundle_urls", "urls") is not None:
        plan = i18n_bundle_blocking(data)
        checks["bundle"] = plan
        if not plan["blocking"]:
            violations.append("语言包未阻塞加载")

    return {
        "locale": locale,
        "device_locale": device_locale,
        "ok": not violations,
        "valid": not violations,
        "violations": violations,
        "checks": checks,
        "fingerprint": _sha256({"locale": locale, "violations": violations}),
    }


def _normalize_bundles(bundles: Mapping, locale: str) -> dict[str, Mapping]:
    if not bundles:
        return {}
    if any(isinstance(v, Mapping) for v in bundles.values()):
        return {str(k): v for k, v in bundles.items()}
    return {locale: bundles}


def fallback_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """按顺序回退：当前语言 → 父语言 → 回退语言 → 键名。

    字段: ``bundles``（``{locale: {key: text}}`` 或单一映射）、``locale``、
    ``fallback_locales``/``fallback_locale``、``keys``/``key``。
    """
    data = _merge(workspace, kwargs)
    locale = str(_first(data, "locale", "lang", default="en"))
    bundles = _first(data, "bundles", "messages")
    if bundles is None:
        bundles = {"en": {"title": "Settle · Invoice 1234", "cta": "Continue"}}
    if not isinstance(bundles, Mapping):
        raise TypeError("bundles 必须是映射")
    locale_bundles = _normalize_bundles(bundles, locale)

    fallback_raw = _first(data, "fallback_locales", "fallbacks", "fallback_locale", "fallback")
    if fallback_raw is None:
        fallback_locales = ["en"]
    else:
        fallback_locales = [str(x) for x in _as_list(fallback_raw)]
    chain = [locale]
    chain.extend(_locale_chain(locale)[1:])
    for item in fallback_locales:
        if item not in chain:
            chain.append(item)

    keys = [str(k) for k in _as_list(_first(data, "keys", "key"))]
    if not keys:
        seen: set[str] = set()
        for item in chain:
            for key in locale_bundles.get(item, {}):
                if str(key) not in seen:
                    seen.add(str(key))
        keys = sorted(seen)
    if not keys:
        raise ValueError("没有可回退的键")

    resolved: dict[str, dict] = {}
    for key in keys:
        for candidate in chain:
            bundle = locale_bundles.get(candidate)
            if bundle and key in bundle and bundle[key] is not None:
                resolved[key] = {
                    "key": key,
                    "text": str(bundle[key]),
                    "locale": candidate,
                    "source": "bundle",
                }
                break
        else:
            resolved[key] = {"key": key, "text": key, "locale": None, "source": "key"}

    used = [item["locale"] for item in resolved.values() if item["locale"]]
    return {
        "locale": locale,
        "chain": chain,
        "keys": keys,
        "resolved": resolved,
        "texts": {key: item["text"] for key, item in resolved.items()},
        "used_locales": sorted(set(used)),
        "uncertain": [item["key"] for item in resolved.values() if item["source"] == "key"],
        "complete": all(item["source"] != "key" for item in resolved.values()),
    }


_OPERATIONS = {
    "load": "load_i18n",
    "build": "build_i18n",
    "render": "render_i18n",
    "validate": "validate_i18n",
    "metrics": "metrics_i18n",
    "audit": "audit_i18n",
    "fallback": "fallback_i18n",
    "layout": "i18n_layout_measure",
    "bidi": "i18n_bidi_split",
    "format": "i18n_format_unify",
    "icon": "i18n_icon_mirror",
    "font": "i18n_font_chain",
}


def determinism_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """同一输入重复执行的确定性签名。

    字段: ``operation``（load/build/render/validate/metrics/audit/fallback/
    layout/bidi/format/icon/font，默认 build）、``runs``（默认 2）。
    """
    data = _merge(workspace, kwargs)
    operation = str(_first(data, "operation", "op", default="build")).lower()
    runs = int(_as_number(_first(data, "runs", "repeats", default=2), "runs"))
    if runs < 1:
        raise ValueError("runs 必须 >= 1")
    fn_name = _OPERATIONS.get(operation)
    if fn_name is None:
        raise ValueError(f"未知 operation: {operation!r}")
    payload = {k: v for k, v in data.items() if k not in {"operation", "op", "runs", "repeats"}}
    fn = globals()[fn_name]

    fingerprints = []
    outputs = []
    for _ in range(runs):
        result = fn(dict(payload))
        outputs.append(result)
        fingerprints.append(_sha256(result))
    stable = len(set(fingerprints)) == 1
    return {
        "operation": operation,
        "runs": runs,
        "stable": stable,
        "deterministic": stable,
        "fingerprints": fingerprints,
        "fingerprint": fingerprints[0],
        "result": outputs[0] if stable else None,
    }


def replay_i18n(workspace: Any = None, **kwargs: Any) -> dict:
    """按事件记录重放一次语言切换，重建每一步的界面状态。

    字段: ``records``/``events``：``[{"type": "switch", "locale": "ar"}, ...]``，
    或简写 ``[{"locale": "ar"}]``。``bundles``：``{locale: {key: text}}``。
    事件类型: switch / format / icon / bidi / measure / text（默认 switch）。
    """
    data = _merge(workspace, kwargs)
    records = _first(data, "records", "events", "steps")
    if records is None:
        records = [{"type": "switch", "locale": "ar"}, {"type": "switch", "locale": "en"}]
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise TypeError("records 必须是列表")
    bundles = _first(data, "bundles", "messages", default={})
    if not isinstance(bundles, Mapping):
        raise TypeError("bundles 必须是映射")

    initial_locale = str(_first(data, "locale", "initial_locale", default="en"))
    current_locale = initial_locale
    states: list[dict] = []
    for index, event in enumerate(records):
        if not isinstance(event, Mapping):
            raise TypeError(f"事件必须是映射: {event!r}")
        kind = str(event.get("type", "switch")).lower()
        state: dict[str, Any] = {"index": index, "type": kind, "locale": current_locale}
        try:
            if kind in {"switch", "set_locale", "locale"}:
                target = event.get("locale", event.get("lang"))
                if target is None:
                    raise ValueError("switch 事件缺少 locale")
                target = str(target)
                current_locale = target
                state["from"] = state["locale"]
                state["to"] = target
                state["locale"] = target
                bundle = bundles.get(target)
                if bundle is not None:
                    if not isinstance(bundle, Mapping):
                        raise TypeError(f"语言包必须是映射: {target}")
                    state["keys"] = len(bundle)
                    state["messages"] = dict(bundle)
            elif kind == "format":
                state["format"] = i18n_format_unify(
                    {
                        "locale": event.get("locale", current_locale),
                        "number": event.get("number"),
                        "date": event.get("date"),
                    }
                )
            elif kind == "icon":
                state["icon"] = i18n_icon_mirror(
                    {
                        "icon": event.get("icon", "arrow_back"),
                        "locale": event.get("locale", current_locale),
                        "dir": event.get("dir"),
                    }
                )
            elif kind == "bidi":
                state["bidi"] = i18n_bidi_split(
                    {"text": event.get("text", "Invoice 1234"), "locale": event.get("locale", current_locale)}
                )
            elif kind == "measure":
                state["layout"] = i18n_layout_measure(
                    {"texts": event.get("texts", _DEFAULT_TEXTS), "locale": event.get("locale", current_locale)}
                )
            elif kind == "text":
                key = event.get("key")
                if key is None:
                    raise ValueError("text 事件缺少 key")
                key = str(key)
                locale = str(event.get("locale", current_locale))
                table = bundles.get(locale, {})
                if not isinstance(table, Mapping):
                    raise TypeError(f"语言包必须是映射: {locale}")
                state["key"] = key
                state["text"] = table.get(key, key)
                state["missing"] = key not in table
            else:
                raise ValueError(f"未知事件类型: {kind!r}")
        except (KeyError, ValueError, TypeError) as exc:
            state["error"] = str(exc)
            state["ok"] = False
        else:
            state["ok"] = True
        states.append(state)

    errors = [s["error"] for s in states if "error" in s]
    return {
        "initial_locale": initial_locale,
        "final_locale": current_locale,
        "steps": states,
        "states": states,
        "count": len(states),
        "ok": not errors,
        "errors": errors,
        "fingerprint": _sha256(states),
    }
