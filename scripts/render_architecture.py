"""生成 docs/architecture-overview.png：分层架构与工单进度图。

只用 Pillow，不引入额外依赖。改布局直接改 BANDS / W 常量即可。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "architecture-overview.png"

FONT_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
]

W, H = 1560, 1130
BG = "#0f172a"
BAND_BG = "#1e293b"
BAND_EDGE = "#334155"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"

DONE = ("#065f46", "#34d399")
NEXT = ("#7c2d12", "#fb923c")
PLAN = ("#1e3a8a", "#93c5fd")
STRETCH = ("#3f3f46", "#a1a1aa")
CORE = ("#4c1d95", "#c4b5fd")


def font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    raise SystemExit("找不到中文字体")


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int
    title: str
    sub: str
    colors: tuple[str, str]


@dataclass(frozen=True)
class Band:
    y: int
    h: int
    label: str
    hint: str
    boxes: tuple[Box, ...]


def make_box(
    x: int,
    y: int,
    w: int,
    h: int,
    title: str,
    sub: str,
    colors: tuple[str, str],
) -> Box:
    return Box(x, y, w, h, title, sub, colors)


image = Image.new("RGB", (W, H), BG)
draw = ImageDraw.Draw(image)

title_font = font(34)
subtitle_font = font(17)
band_font = font(19)
box_font = font(19)
box_sub_font = font(14)
legend_font = font(16)

draw.text((56, 40), "Reliable Agent Runtime — 开发架构与进度", fill=TEXT, font=title_font)
draw.text(
    (56, 88),
    "分层单向依赖：interfaces → application → domain ← infrastructure（ADR-0001）",
    fill=MUTED,
    font=subtitle_font,
)
draw.text(
    (56, 114),
    "色块：已完成 / 下一个 / 计划中 / stretch；括号内为工单号",
    fill=MUTED,
    font=subtitle_font,
)

bands: list[Band] = [
    Band(
        y=170,
        h=150,
        label="interfaces",
        hint="只做输入输出转换，不含决策",
        boxes=(
            make_box(200, 222, 380, 86, "CLI  (T8)", "rar ask / rar run --fixture", DONE),
            make_box(610, 222, 380, 86, "HTTP API  (M6)", "FastAPI，可选 extra", STRETCH),
            make_box(1020, 222, 400, 86, "事件查看器  (M4)", "run 步骤 / 耗时 / 审批", PLAN),
        ),
    ),
    Band(
        y=350,
        h=210,
        label="application",
        hint="编排：状态机、预算、策略装配",
        boxes=(
            make_box(
                200,
                402,
                590,
                150,
                "AgentLoop  (T4)",
                "状态机 · tool_call_id 配对 · 限制 · 取消",
                DONE,
            ),
            make_box(
                830, 402, 290, 150, "Policy  (T5 静态/M2)", "allow / deny /\nrequire_approval", DONE
            ),
            make_box(1150, 402, 270, 150, "ContextEngine  (M3)", "预算 · 裁剪 · 压缩", PLAN),
        ),
    ),
    Band(
        y=590,
        h=170,
        label="domain",
        hint="纯数据 + Protocol，禁止 import 外层",
        boxes=(
            make_box(
                200,
                642,
                300,
                110,
                "实体  (T2)",
                "Message · ToolCall\nToolResult · RuntimeEvent",
                DONE,
            ),
            make_box(530, 642, 300, 110, "状态机  (T2)", "RunStatus\ntransition table", DONE),
            make_box(860, 642, 300, 110, "错误  (T2)", "ErrorCode × 12\nToolError", DONE),
            make_box(
                1190, 642, 230, 110, "协议  (T3…)", "Provider · Tool\nPolicy · Persistence", CORE
            ),
        ),
    ),
    Band(
        y=790,
        h=200,
        label="infrastructure",
        hint="适配器：把外部世界翻译成 domain 协议",
        boxes=(
            make_box(200, 842, 222, 120, "FakeProvider  (T3)", "剧本 · 录请求\n错误注入", DONE),
            make_box(
                446, 842, 222, 120, "OpenAI-compat  (T7)", "chat.completions\nhttpx，无 SDK", DONE
            ),
            make_box(692, 842, 222, 120, "只读工具  (T5)", "read_file\nsearch_text", DONE),
            make_box(938, 842, 222, 120, "命令工具  (T6)", "run_command\n白名单 + 超时", DONE),
            make_box(1184, 842, 236, 120, "持久化  (M4)", "内存 → SQLite\n租约 + fencing", PLAN),
        ),
    ),
]

for band in bands:
    draw.rounded_rectangle(
        (56, band.y, W - 56, band.y + band.h),
        radius=16,
        fill=BAND_BG,
        outline=BAND_EDGE,
        width=2,
    )
    draw.text((80, band.y + 14), band.label, fill=TEXT, font=band_font)
    hint_width = draw.textlength(band.hint, font=box_sub_font)
    draw.text((W - 84 - hint_width, band.y + 20), band.hint, fill=MUTED, font=box_sub_font)

for band in bands:
    for box in band.boxes:
        fill, edge = box.colors
        draw.rounded_rectangle(
            (box.x, box.y, box.x + box.w, box.y + box.h),
            radius=12,
            fill=fill,
            outline=edge,
            width=2,
        )
        lines = box.title.split("\n")
        text_y = box.y + 18
        for line in lines:
            draw.text((box.x + 18, text_y), line, fill=TEXT, font=box_font)
            text_y += 24
        sub_y = text_y + 4
        for line in box.sub.split("\n"):
            draw.text((box.x + 18, sub_y), line, fill=MUTED, font=box_sub_font)
            sub_y += 20


# 依赖方向：上层向下依赖，infrastructure 向上实现 domain 协议
def arrow(x: int, y_from: int, y_to: int, label: str) -> None:
    draw.line((x, y_from, x, y_to), fill="#64748b", width=3)
    step = 12 if y_to > y_from else -12
    draw.polygon(
        [(x, y_to), (x - 8, y_to - step), (x + 8, y_to - step)],
        fill="#64748b",
    )
    draw.text((x + 14, (y_from + y_to) // 2 - 8), label, fill="#64748b", font=box_sub_font)


arrow(760, 322, 344, "依赖")
arrow(760, 562, 584, "依赖")
arrow(760, 788, 766, "实现协议")

# 图例
legend_y = 1026
items = [
    ("已完成", DONE),
    ("下一个工单", NEXT),
    ("计划中", PLAN),
    ("跨里程碑协议", CORE),
    ("stretch", STRETCH),
]
x = 80
for label, colors in items:
    draw.rounded_rectangle(
        (x, legend_y, x + 26, legend_y + 26), radius=6, fill=colors[0], outline=colors[1], width=2
    )
    draw.text((x + 36, legend_y + 3), label, fill=MUTED, font=legend_font)
    x += 36 + int(draw.textlength(label, font=legend_font)) + 34

draw.text(
    (80, legend_y + 44),
    "当前 692 个测试通过；M1–M3 完成，M4-T1–T4 完成（Persistence 协议、schema、SqlitePersistence、租约 guard 与 claim）。",
    fill=MUTED,
    font=box_sub_font,
)

OUT.parent.mkdir(parents=True, exist_ok=True)
image.save(OUT)
print(f"wrote {OUT}")
