"""Generate a dense, product-style 10-slide Bento presentation perpetuum_mobile.pptx
with top navigation breadcrumbs and DPI=300 matplotlib mechanism diagrams.
"""

import os
import math
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches

from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE


# Unified Palette
DEEP_BLUE = RGBColor(0x1E, 0x3A, 0x8A)     # #1E3A8A
NAVY_BLUE = RGBColor(0x17, 0x25, 0x54)     # #172554
STEEL_BLUE = RGBColor(0x2B, 0x4C, 0x7E)    # #2B4C7E
BG_LIGHT = RGBColor(0xF1, 0xF5, 0xF9)      # #F1F5F9
WHITE = RGBColor(0xFF, 0xFF, 0xFF)         # #FFFFFF
CARD_SHADOW = RGBColor(0xCB, 0xD5, 0xE1)   # #CBD5E1
CARD_BORDER = RGBColor(0xE2, 0xE8, 0xF0)   # #E2E8F0
TEXT_DARK = RGBColor(0x0F, 0x17, 0x2A)     # #0F172A
TEXT_MUTED = RGBColor(0x47, 0x55, 0x69)    # #475569
TEXT_FAINT = RGBColor(0x94, 0xA3, 0xB8)    # #94A3B8
TEXT_LIGHT = RGBColor(0xF8, 0xFA, 0xFC)    # #F8FAFC
TEXT_SUB_BLUE = RGBColor(0xBF, 0xDB, 0xFE) # #BFDBFE
ACCENT_BLUE = RGBColor(0x3B, 0x82, 0xF6)   # #3B82F6
BLUE_TINT = RGBColor(0xEF, 0xF6, 0xFF)     # #EFF6FF
BLUE_TINT_DARK = RGBColor(0x1E, 0x40, 0xAF)
CORAL_RED = RGBColor(0xEF, 0x44, 0x44)     # #EF4444
RED_TINT = RGBColor(0xFE, 0xF2, 0xF2)      # #FEF2F2
RED_DARK = RGBColor(0x99, 0x1B, 0x1B)

FONT_NAME = "Arial"
CHART_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_charts")

NAV_ITEMS = [
    ("ВВЕДЕНИЕ", 1.28),
    ("КЛАССИФИКАЦИЯ", 1.98),
    ("ИСТОРИЯ И СХЕМЫ", 2.15),
    ("ТЕРМОДИНАМИКА", 2.02),
    ("ПРОВЕРКА ФЕЙКОВ", 2.12),
    ("ВЫВОДЫ", 1.18),
]


def make_charts():
    os.makedirs(CHART_DIR, exist_ok=True)
    plt.rcParams["font.family"] = "DejaVu Sans"

    # -------------------------------------------------------------------------
    # 1. Slide 04: Architectural Energy Pipeline (PM1, PM2, PM3 violations)
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(6.6, 4.7), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")
    ax.set_xlim(0, 13.2)
    ax.set_ylim(0, 9.2)
    ax.axis("off")

    ax.text(6.6, 8.85, "Архитектурный пайплайн: где нарушаются законы термодинамики",
            ha="center", va="center", fontsize=10.2, fontweight="bold", color="#0F172A")

    def draw_node(x, y, w, h, title, sub, bg, edge, title_c="#0F172A", sub_c="#475569"):
        box = patches.FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.05,rounding_size=0.22",
                                     facecolor=bg, edgecolor=edge, linewidth=1.8, zorder=2)
        ax.add_patch(box)
        ax.text(x + w / 2, y + h * 0.65, title, ha="center", va="center",
                fontsize=7.6, fontweight="bold", color=title_c, zorder=3)
        ax.text(x + w / 2, y + h * 0.28, sub, ha="center", va="center",
                fontsize=7.3, color=sub_c, zorder=3)

    draw_node(0.25, 6.15, 3.45, 1.55, "Подвод энергии Eзатр", "Нагреватель T₁", "#EFF6FF", "#3B82F6", "#1E3A8A")
    draw_node(4.75, 6.15, 3.50, 1.55, "Система", "Рабочее тело (ΔU = 0)", "#1E3A8A", "#1E3A8A", "#FFFFFF", "#BFDBFE")
    draw_node(9.35, 6.95, 3.55, 1.10, "Полезная работа A", "Aпол = Q₁ − Q₂", "#EFF6FF", "#3B82F6", "#1E3A8A")
    draw_node(9.35, 5.35, 3.55, 1.15, "Потери / Холодильник", "Q₂ > 0 при T₂ > 0 К", "#F1F5F9", "#64748B", "#0F172A")

    ax.annotate("", xy=(4.68, 6.93), xytext=(3.78, 6.93),
                arrowprops=dict(arrowstyle="-|>", color="#3B82F6", lw=2.2, mutation_scale=14), zorder=4)
    ax.annotate("", xy=(9.28, 7.48), xytext=(8.32, 7.12),
                arrowprops=dict(arrowstyle="-|>", color="#3B82F6", lw=2.2, mutation_scale=14), zorder=4)
    ax.annotate("", xy=(9.28, 5.95), xytext=(8.32, 6.62),
                arrowprops=dict(arrowstyle="-|>", color="#64748B", lw=2.0, mutation_scale=14), zorder=4)

    violations = [
        (0.25, "ЗАПРЕТ ВД 1 РОДА", "Eзатр = 0, но A > 0", "Нарушает 1-е начало:\nQ = ΔU + A (η > 100%)"),
        (4.62, "ЗАПРЕТ ВД 2 РОДА", "Потери Q₂ = 0", "Нарушает 2-е начало:\nΔS ≥ 0, цикл Карно"),
        (9.00, "ЗАПРЕТ ВД 3 РОДА", "Холодильник T₂ = 0 К", "Нарушает 3-е начало:\n0 К недостижим"),
    ]
    for x, badge_txt, head, body in violations:
        card = patches.FancyBboxPatch((x, 0.45), 3.95, 3.55, boxstyle="round,pad=0.05,rounding_size=0.22",
                                      facecolor="#FEF2F2", edgecolor="#EF4444", linewidth=1.7, zorder=2)
        ax.add_patch(card)
        b = patches.FancyBboxPatch((x + 0.30, 3.35), 3.35, 0.45, boxstyle="round,pad=0.02,rounding_size=0.12",
                                   facecolor="#EF4444", edgecolor="none", zorder=3)
        ax.add_patch(b)
        ax.text(x + 1.975, 3.575, badge_txt, ha="center", va="center", fontsize=8.0, fontweight="bold", color="#FFFFFF", zorder=4)
        ax.text(x + 1.975, 2.55, head, ha="center", va="center", fontsize=8.4, fontweight="bold", color="#991B1B", zorder=4)
        ax.text(x + 1.975, 1.35, body, ha="center", va="center", fontsize=7.8, color="#0F172A", linespacing=1.35, zorder=4)

    ax.annotate("", xy=(2.2, 4.08), xytext=(2.0, 6.08),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=1.6, ls="--", mutation_scale=12))
    ax.annotate("", xy=(6.6, 4.08), xytext=(10.2, 5.28),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=1.6, ls="--", mutation_scale=12))
    ax.annotate("", xy=(11.0, 4.08), xytext=(11.4, 5.28),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=1.6, ls="--", mutation_scale=12))

    p_s4 = os.path.join(CHART_DIR, "fig_s4_pipeline.png")
    plt.savefig(p_s4, transparent=True, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # 2. Slide 05a: Bhaskara II Wheel (Moments Mправ = Mлев)
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(5.5, 3.7), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")
    ax.set_xlim(-3.2, 3.2)
    ax.set_ylim(-2.45, 2.35)
    ax.set_aspect("equal")
    ax.axis("off")

    # Outer & inner wheel
    wheel = patches.Circle((0, 0), 1.65, facecolor="#EFF6FF", edgecolor="#1E3A8A", linewidth=2.6)
    ax.add_patch(wheel)
    hub = patches.Circle((0, 0), 0.16, facecolor="#1E3A8A", edgecolor="#FFFFFF", linewidth=1.5, zorder=5)
    ax.add_patch(hub)

    # Vertical center axis dashed
    ax.plot([0, 0], [-1.95, 1.95], color="#94A3B8", lw=1.1, ls="--", zorder=2)

    # 8 tilted capsules around rim
    angles = [20, 65, 110, 155, 200, 245, 290, 335]
    for a in angles:
        rad = math.radians(a)
        cx, cy = 1.22 * math.cos(rad), 1.22 * math.sin(rad)
        tilt = a + 35
        rect = patches.FancyBboxPatch((cx - 0.34, cy - 0.11), 0.68, 0.22,
                                      boxstyle="round,pad=0.02,rounding_size=0.08",
                                      facecolor="#FFFFFF", edgecolor="#3B82F6", linewidth=1.3,
                                      mutation_aspect=1.0, zorder=3)
        t = matplotlib.transforms.Affine2D().rotate_deg_around(cx, cy, tilt) + ax.transData
        rect.set_transform(t)
        ax.add_patch(rect)

        # Mercury blob (right side further from center, left side closer)
        offset = 0.20 if math.cos(rad) >= 0 else -0.20
        bx = cx + offset * math.cos(math.radians(tilt))
        by = cy + offset * math.sin(math.radians(tilt))
        blob = patches.Circle((bx, by), 0.085, facecolor="#EF4444" if math.cos(rad) >= 0 else "#1E3A8A", zorder=4)
        ax.add_patch(blob)

    # Lever arms dлев and dправ
    ax.annotate("", xy=(-0.82, -1.85), xytext=(0, -1.85),
                arrowprops=dict(arrowstyle="<->", color="#1E3A8A", lw=1.8))
    ax.text(-0.42, -2.18, "dлев", ha="center", va="center", fontsize=10, fontweight="bold", color="#1E3A8A")

    ax.annotate("", xy=(1.38, -1.85), xytext=(0, -1.85),
                arrowprops=dict(arrowstyle="<->", color="#EF4444", lw=1.8))
    ax.text(0.72, -2.18, "dправ", ha="center", va="center", fontsize=10, fontweight="bold", color="#EF4444")

    # Force vectors mg
    ax.annotate("", xy=(-1.55, -0.85), xytext=(-1.55, 0.0),
                arrowprops=dict(arrowstyle="-|>", color="#1E3A8A", lw=2.0, mutation_scale=12))
    ax.text(-2.25, -0.45, "Nлев · mg", ha="center", va="center", fontsize=9.2, fontweight="bold", color="#1E3A8A")

    ax.annotate("", xy=(1.75, -0.85), xytext=(1.75, 0.0),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=2.0, mutation_scale=12))
    ax.text(2.45, -0.45, "Nправ · mg", ha="center", va="center", fontsize=9.2, fontweight="bold", color="#EF4444")

    ax.text(0, 2.12, "Колесо Бхаскары II: Mправ = Mлев  ⇒  Mрез = 0",
            ha="center", va="center", fontsize=10.5, fontweight="bold", color="#0F172A")

    p_s5a = os.path.join(CHART_DIR, "fig_s5_bhaskara.png")
    plt.savefig(p_s5a, transparent=True, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # 3. Slide 05b: Wilkins Magnetic Ramp
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(5.5, 3.7), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 6.6)
    ax.axis("off")

    ax.text(5.0, 6.2, "Магнитная горка Уилкинса: Aконтур = 0",
            ha="center", va="center", fontsize=10.5, fontweight="bold", color="#0F172A")

    # Support column
    col = patches.Rectangle((7.2, 0.8), 0.75, 4.4, facecolor="#CBD5E1", edgecolor="#475569", lw=1.5)
    ax.add_patch(col)
    # Magnet at top
    mag_n = patches.Rectangle((6.85, 5.0), 0.7, 0.65, facecolor="#EF4444", edgecolor="#0F172A", lw=1.4)
    mag_s = patches.Rectangle((7.55, 5.0), 0.7, 0.65, facecolor="#3B82F6", edgecolor="#0F172A", lw=1.4)
    ax.add_patch(mag_n)
    ax.add_patch(mag_s)
    ax.text(7.20, 5.32, "N", ha="center", va="center", fontsize=9, fontweight="bold", color="#FFFFFF")
    ax.text(7.90, 5.32, "S", ha="center", va="center", fontsize=9, fontweight="bold", color="#FFFFFF")
    ax.text(8.95, 5.32, "Магнит", ha="left", va="center", fontsize=9, fontweight="bold", color="#0F172A")

    # Upper ramp with gap/hole before magnet
    ax.plot([1.2, 5.65], [1.2, 3.95], color="#1E3A8A", lw=4.0)
    ax.plot([6.35, 7.2], [4.38, 4.9], color="#1E3A8A", lw=4.0)
    ax.text(6.15, 3.92, "Отверстие", ha="left", va="top", fontsize=8.0, fontweight="bold", color="#EF4444")

    # Lower curved return chute
    ax.plot([6.0, 5.2, 2.8, 1.2], [3.75, 2.3, 1.35, 1.2], color="#475569", lw=2.8)
    ax.text(4.3, 1.3, "Нижний жёлоб", ha="center", va="top", fontsize=8.5, color="#475569", fontweight="bold")

    # Ball on ramp + arrow up
    ball1 = patches.Circle((3.6, 2.85), 0.24, facecolor="#3B82F6", edgecolor="#0F172A", lw=1.4, zorder=5)
    ax.add_patch(ball1)
    ax.annotate("", xy=(5.2, 3.85), xytext=(3.95, 3.08),
                arrowprops=dict(arrowstyle="-|>", color="#3B82F6", lw=2.2, mutation_scale=13))
    ax.text(2.55, 3.35, "Притяжение\nмагнита", ha="center", va="center", fontsize=8.5, fontweight="bold", color="#1E3A8A")

    # Stuck ball under magnet (error)
    ball2 = patches.Circle((6.05, 3.92), 0.23, facecolor="#EF4444", edgecolor="#991B1B", lw=1.5, zorder=5)
    ax.add_patch(ball2)
    ax.annotate("", xy=(5.95, 3.1), xytext=(6.03, 3.65),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=2.0, ls="--", mutation_scale=12))

    # Error badge
    err = patches.FancyBboxPatch((0.35, 4.70), 5.35, 1.05, boxstyle="round,pad=0.05,rounding_size=0.18",
                                 facecolor="#FEF2F2", edgecolor="#EF4444", lw=1.4)
    ax.add_patch(err)
    ax.text(3.025, 5.225, "Противоречие:\nсильный магнит не отпустит шарик вниз,\nслабый — не поднимет его вверх",
            ha="center", va="center", fontsize=7.6, fontweight="bold", color="#991B1B", linespacing=1.28)

    p_s5b = os.path.join(CHART_DIR, "fig_s5_wilkins.png")
    plt.savefig(p_s5b, transparent=True, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # 4. Slide 06a: Robert Fludd's Water Mill
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(5.5, 3.6), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 6.5)
    ax.axis("off")

    ax.text(5.0, 6.15, "Мельница Роберта Фладда (1618 г.)",
            ha="center", va="center", fontsize=10.5, fontweight="bold", color="#0F172A")

    # Upper tank
    tank_top = patches.Rectangle((1.2, 4.4), 2.8, 1.15, facecolor="#DBEAFE", edgecolor="#1E3A8A", lw=1.8)
    ax.add_patch(tank_top)
    ax.text(2.6, 4.98, "Верхний бак", ha="center", va="center", fontsize=9.2, fontweight="bold", color="#1E3A8A")

    # Lower basin
    tank_bot = patches.Rectangle((1.2, 0.55), 7.4, 0.85, facecolor="#DBEAFE", edgecolor="#1E3A8A", lw=1.8)
    ax.add_patch(tank_bot)
    ax.text(4.9, 0.97, "Нижний резервуар", ha="center", va="center", fontsize=8.8, fontweight="bold", color="#1E3A8A")

    # Falling water arrow
    ax.annotate("", xy=(2.5, 2.95), xytext=(2.5, 4.38),
                arrowprops=dict(arrowstyle="-|>", color="#3B82F6", lw=3.2, mutation_scale=14))
    ax.text(1.4, 3.7, "Падение\nводы", ha="center", va="center", fontsize=8.5, fontweight="bold", color="#1E3A8A")

    # Water wheel
    wheel = patches.Circle((2.6, 2.25), 0.72, facecolor="#EFF6FF", edgecolor="#1E3A8A", lw=2.2)
    ax.add_patch(wheel)
    for ang in range(0, 360, 45):
        r = math.radians(ang)
        ax.plot([2.6, 2.6 + 0.85 * math.cos(r)], [2.25, 2.25 + 0.85 * math.sin(r)], color="#1E3A8A", lw=1.5)
    ax.text(2.6, 2.25, "КПД\n20–30%", ha="center", va="center", fontsize=7.8, fontweight="bold", color="#0F172A",
            bbox=dict(boxstyle="round,pad=0.15", facecolor="#FFFFFF", edgecolor="#3B82F6"))

    # Shaft to Archimedes screw
    ax.plot([3.32, 6.2], [2.25, 2.25], color="#475569", lw=2.5, ls="--")
    ax.text(4.75, 2.52, "Передача", ha="center", va="bottom", fontsize=8.2, color="#475569", fontweight="bold")

    # Tilted Archimedes screw
    screw = patches.FancyBboxPatch((5.8, 1.35), 0.78, 2.95, boxstyle="round,pad=0.02,rounding_size=0.12",
                                   facecolor="#E2E8F0", edgecolor="#1E3A8A", lw=1.8)
    t_s = matplotlib.transforms.Affine2D().rotate_deg_around(6.2, 2.8, 22) + ax.transData
    screw.set_transform(t_s)
    ax.add_patch(screw)
    ax.annotate("", xy=(4.05, 4.70), xytext=(6.45, 1.55),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=2.2, mutation_scale=13))
    ax.text(7.75, 2.90, "Архимедов\nвинт вверх", ha="center", va="center", fontsize=8.6, fontweight="bold", color="#0F172A")

    # Warning box
    warn = patches.FancyBboxPatch((4.65, 4.45), 5.05, 1.15, boxstyle="round,pad=0.05,rounding_size=0.18",
                                  facecolor="#FEF2F2", edgecolor="#EF4444", lw=1.4)
    ax.add_patch(warn)
    ax.text(7.175, 5.025, "Потери на трение:\nвверх возвращается лишь часть воды,\nверхний бак быстро пустеет",
            ha="center", va="center", fontsize=7.6, fontweight="bold", color="#991B1B", linespacing=1.28)

    p_s6a = os.path.join(CHART_DIR, "fig_s6_fludd.png")
    plt.savefig(p_s6a, transparent=True, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # 5. Slide 06b: Float Perpetual Motion Machine
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(5.5, 3.6), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 6.5)
    ax.axis("off")

    ax.text(5.0, 6.15, "Поплавковый двигатель: Aвхода = Aвсплытия",
            ha="center", va="center", fontsize=10.5, fontweight="bold", color="#0F172A")

    # Water column
    col_w = patches.Rectangle((3.4, 0.7), 2.8, 4.5, facecolor="#DBEAFE", edgecolor="#1E3A8A", lw=2.0)
    ax.add_patch(col_w)
    ax.text(4.8, 5.45, "Столб воды (глубина h)", ha="center", va="center", fontsize=9, fontweight="bold", color="#1E3A8A")

    # Depth h arrow
    ax.annotate("", xy=(6.55, 0.7), xytext=(6.55, 5.2),
                arrowprops=dict(arrowstyle="<->", color="#1E3A8A", lw=1.8))
    ax.text(6.85, 2.95, "h", ha="left", va="center", fontsize=11, fontweight="bold", color="#1E3A8A")

    # Float inside water + buoyant arrow up
    fl1 = patches.Circle((4.8, 2.95), 0.42, facecolor="#FFFFFF", edgecolor="#3B82F6", lw=2.2, zorder=4)
    ax.add_patch(fl1)
    ax.annotate("", xy=(4.8, 4.35), xytext=(4.8, 3.45),
                arrowprops=dict(arrowstyle="-|>", color="#3B82F6", lw=2.4, mutation_scale=13))
    ax.text(4.8, 4.65, "FА = ρgV", ha="center", va="center", fontsize=9.2, fontweight="bold", color="#1E3A8A")

    # Bottom valve + incoming float + arrow in
    fl0 = patches.Circle((2.2, 1.35), 0.42, facecolor="#FFFFFF", edgecolor="#EF4444", lw=2.2, zorder=4)
    ax.add_patch(fl0)
    ax.annotate("", xy=(3.35, 1.35), xytext=(2.68, 1.35),
                arrowprops=dict(arrowstyle="-|>", color="#EF4444", lw=2.4, mutation_scale=13))
    ax.text(1.85, 2.35, "Нижний\nклапан", ha="center", va="center", fontsize=8.5, fontweight="bold", color="#475569")

    # Callout box right
    box_r = patches.FancyBboxPatch((7.05, 1.05), 2.85, 3.55, boxstyle="round,pad=0.05,rounding_size=0.18",
                                   facecolor="#FEF2F2", edgecolor="#EF4444", lw=1.4)
    ax.add_patch(box_r)
    ax.text(8.475, 2.82,
            "Давление у дна:\np = ρgh\n\nРабота входа:\nAвхода = ρghV\n\nВыигрыша\nв работе нет!",
            ha="center", va="center", fontsize=7.9, fontweight="bold", color="#991B1B", linespacing=1.25)

    p_s6b = os.path.join(CHART_DIR, "fig_s6_float.png")
    plt.savefig(p_s6b, transparent=True, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # 6. Slide 07: Horizontal Energy Balance Bar Chart
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(5.8, 2.7), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")

    y = [1, 0]
    ax.barh(y[1], 73.5, height=0.46, color="#3B82F6")
    ax.barh(y[1], 26.5, left=73.5, height=0.46, color="#94A3B8")
    ax.barh(y[0], 100.0, height=0.46, color="#EF4444", alpha=0.88, hatch="//", edgecolor="#991B1B")

    ax.text(36.75, 0, "73,5% полезная работа (58,8 кДж)", ha="center", va="center",
            color="#FFFFFF", fontsize=9.2, fontweight="bold")
    ax.text(86.75, 0, "26,5%\nпотери", ha="center", va="center",
            color="#0F172A", fontsize=8.2, fontweight="bold")
    ax.text(50, 1, "Заявлено >100% без затрат — ЗАПРЕТ", ha="center", va="center",
            color="#FFFFFF", fontsize=9.5, fontweight="bold")

    ax.set_yticks(y)
    ax.set_yticklabels(["ВД1 (проект)\nEзатр = 0", "Электрокран\n(Eзатр = 80 кДж)"],
                       fontsize=9.2, fontweight="bold", color="#0F172A")
    ax.set_xlim(0, 108)
    ax.set_xlabel("Доля от подведённой энергии, %", fontsize=9.2, color="#475569")
    ax.set_title("Сравнение КПД реального механизма и ВД1", fontsize=11, fontweight="bold", color="#0F172A", pad=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.tick_params(axis="x", colors="#475569", labelsize=9)
    ax.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")

    p_s7 = os.path.join(CHART_DIR, "fig_s7_energy.png")
    plt.savefig(p_s7, transparent=True, bbox_inches="tight", pad_inches=0.08)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # 7. Slide 08: Carnot Max Efficiency Bar Chart (fixed title, no clipping!)
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(5.9, 4.35), dpi=300)
    fig.patch.set_alpha(0.0)
    ax.set_facecolor("none")

    labels = [
        "Дизель\n(1800→300 К)",
        "Турбина ТЭС\n(823→300 К)",
        "Геотерм.\n(373→293 К)",
        "Океанский ВД2\n(293→293 К)",
    ]
    values = [83.3, 63.5, 21.4, 0.0]
    colors = ["#1E3A8A", "#3B82F6", "#60A5FA", "#EF4444"]

    bars = ax.bar(range(len(labels)), values, width=0.52, color=colors, zorder=3)
    for bar, val in zip(bars, values):
        lbl = f"{val:.1f}%".replace(".", ",") if val > 0 else "0% (запрет)"
        txt_c = "#EF4444" if val == 0 else "#0F172A"
        ax.text(bar.get_x() + bar.get_width() / 2, val + 2.5, lbl,
                ha="center", va="bottom", fontsize=10, fontweight="bold", color=txt_c)

    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=8.8, fontweight="bold", color="#0F172A")
    ax.set_ylim(0, 100)
    ax.set_ylabel("Предельный КПД Карно, %", fontsize=9.5, color="#475569", fontweight="bold")
    ax.set_title("Предельный КПД цикла Карно\nηmax = 1 − T₂ / T₁",
                 fontsize=10.8, fontweight="bold", color="#0F172A", pad=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.tick_params(axis="y", colors="#475569", labelsize=9)
    ax.grid(axis="y", linestyle="--", alpha=0.4, color="#94A3B8", zorder=0)

    p_s8 = os.path.join(CHART_DIR, "fig_s8_carnot.png")
    plt.savefig(p_s8, transparent=True, bbox_inches="tight", pad_inches=0.10)
    plt.close(fig)

    return p_s4, p_s5a, p_s5b, p_s6a, p_s6b, p_s7, p_s8


def set_bg(slide, color):
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_rect(slide, left, top, width, height, fill_color, border_color=None, border_pt=1.0, rounded=False, radius=0.05):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(shape_type, Inches(left), Inches(top), Inches(width), Inches(height))
    if rounded and len(shp.adjustments) > 0:
        shp.adjustments[0] = radius
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill_color
    if border_color is not None:
        shp.line.color.rgb = border_color
        shp.line.width = Pt(border_pt)
    else:
        shp.line.fill.background()
    return shp


def add_bento_card(slide, left, top, width, height, fill_color=WHITE, border_color=CARD_BORDER,
                   border_pt=1.0, shadow=True, top_accent=None, left_accent=None):
    if shadow:
        add_rect(slide, left + 0.035, top + 0.035, width, height, CARD_SHADOW, rounded=True, radius=0.04)
    card = add_rect(slide, left, top, width, height, fill_color, border_color, border_pt, rounded=True, radius=0.04)
    if top_accent is not None:
        add_rect(slide, left + 0.12, top, width - 0.24, 0.06, top_accent)
    if left_accent is not None:
        add_rect(slide, left, top + 0.12, 0.07, height - 0.24, left_accent)
    return card


def add_textbox(slide, left, top, width, height, text, font_size=16, bold=False,
                color=TEXT_DARK, align=PP_ALIGN.LEFT, line_spacing=1.22, valign=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.03)
    tf.margin_right = Inches(0.03)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = valign

    lines = text.split("\n")
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = line
        p.alignment = align
        p.line_spacing = line_spacing
        p.space_after = Pt(3)
        for run in p.runs:
            run.font.name = FONT_NAME
            run.font.size = Pt(font_size)
            run.font.bold = bold
            run.font.color.rgb = color
    return tb


def add_badge(slide, left, top, width, height, text, bg_color, text_color=WHITE, font_size=10.5):
    add_rect(slide, left, top, width, height, bg_color, rounded=True, radius=0.35)
    add_textbox(slide, left + 0.04, top, width - 0.08, height, text,
                font_size=font_size, bold=True, color=text_color,
                align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.0)


def add_nav_bar(slide, active_section, slide_num, dark_mode=False):
    bar_bg = NAVY_BLUE if dark_mode else WHITE
    bar_border = STEEL_BLUE if dark_mode else CARD_BORDER
    add_rect(slide, 0.55, 0.24, 12.23, 0.44, bar_bg, bar_border, 1.0, rounded=True, radius=0.25)

    x = 0.72
    for label, w in NAV_ITEMS:
        is_active = (label == active_section)
        if is_active:
            add_rect(slide, x, 0.30, w, 0.32, ACCENT_BLUE, rounded=True, radius=0.45)
            add_textbox(slide, x + 0.02, 0.30, w - 0.04, 0.32, label,
                        font_size=9.5, bold=True, color=WHITE,
                        align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.0)
        else:
            txt_c = TEXT_FAINT if dark_mode else TEXT_FAINT
            add_textbox(slide, x + 0.02, 0.30, w - 0.04, 0.32, label,
                        font_size=9.5, bold=True, color=txt_c,
                        align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.0)
        x += w + 0.06

    # Slide number pill on the far right of nav bar
    num_c = TEXT_SUB_BLUE if dark_mode else DEEP_BLUE
    add_textbox(slide, 11.75, 0.30, 0.90, 0.32, f"{slide_num:02d} / 10",
                font_size=10.5, bold=True, color=num_c,
                align=PP_ALIGN.RIGHT, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.0)


def add_slide_header(slide, title, active_section, slide_num, dark_mode=False):
    set_bg(slide, DEEP_BLUE if dark_mode else BG_LIGHT)
    add_nav_bar(slide, active_section, slide_num, dark_mode=dark_mode)
    t_color = TEXT_LIGHT if dark_mode else TEXT_DARK
    add_textbox(slide, 0.55, 0.80, 12.23, 0.55, title,
                font_size=28, bold=True, color=t_color, line_spacing=1.05)


def style_cell(cell, text, font_size=14.5, bold=False, color=TEXT_DARK, bg_color=None, align=PP_ALIGN.LEFT):
    if bg_color is not None:
        cell.fill.solid()
        cell.fill.fore_color.rgb = bg_color
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.margin_left = Inches(0.14)
    cell.margin_right = Inches(0.12)
    cell.margin_top = Inches(0.08)
    cell.margin_bottom = Inches(0.08)
    tf = cell.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = text
    p.alignment = align
    p.line_spacing = 1.18
    for run in p.runs:
        run.font.name = FONT_NAME
        run.font.size = Pt(font_size)
        run.font.bold = bold
        run.font.color.rgb = color


def build_presentation(out_path):
    p_s4, p_s5a, p_s5b, p_s6a, p_s6b, p_s7, p_s8 = make_charts()

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # =========================================================================
    # SLIDE 01: Title Slide (Deep Blue #1E3A8A Bento Hero)
    # =========================================================================
    s1 = prs.slides.add_slide(blank)
    set_bg(s1, DEEP_BLUE)

    # Subtle decorative geometric frame lines on right
    add_rect(s1, 0.75, 0.75, 11.83, 6.0, NAVY_BLUE, STEEL_BLUE, 1.5, rounded=True, radius=0.03)

    add_badge(s1, 1.15, 1.15, 3.65, 0.42, "ПРОЕКТ ПО ФИЗИКЕ  ·  10 КЛАСС", ACCENT_BLUE, WHITE, 11.5)
    add_badge(s1, 9.45, 1.15, 2.70, 0.42, "ГБОУ «ЛИЦЕЙ № 1533»", STEEL_BLUE, TEXT_LIGHT, 11)

    add_rect(s1, 1.15, 2.00, 0.09, 2.25, ACCENT_BLUE)
    add_textbox(s1, 1.45, 1.92, 10.6, 2.40,
                "Вечный двигатель:\nистория, классификация\nи физическая невозможность",
                font_size=40, bold=True, color=TEXT_LIGHT, line_spacing=1.12)

    add_textbox(s1, 1.45, 4.45, 10.5, 0.60,
                "Анализ исторических проектов, законы термодинамики и научная проверка современных фейков",
                font_size=17, bold=False, color=TEXT_SUB_BLUE)

    # Bottom Bento metadata cards
    add_rect(s1, 1.15, 5.30, 7.65, 1.05, STEEL_BLUE, ACCENT_BLUE, 1.0, rounded=True, radius=0.08)
    add_textbox(s1, 1.40, 5.42, 7.15, 0.25, "АВТОРЫ ПРОЕКТА", font_size=10, bold=True, color=TEXT_SUB_BLUE)
    add_textbox(s1, 1.40, 5.72, 7.15, 0.50,
                "Кураш Николай  •  Бурцев Филипп  •  Богданов Илья  •  Конников Вячеслав",
                font_size=15, bold=True, color=WHITE)

    add_rect(s1, 9.05, 5.30, 3.10, 1.05, STEEL_BLUE, ACCENT_BLUE, 1.0, rounded=True, radius=0.08)
    add_textbox(s1, 9.25, 5.42, 2.70, 0.25, "ГОРОД И ГОД", font_size=10, bold=True, color=TEXT_SUB_BLUE)
    add_textbox(s1, 9.25, 5.72, 2.70, 0.50, "Москва, 2026", font_size=18, bold=True, color=WHITE)

    # =========================================================================
    # SLIDE 02: Relevance, Goal & Tasks (Dense Bento Grid)
    # =========================================================================
    s2 = prs.slides.add_slide(blank)
    add_slide_header(s2, "Актуальность, цель и задачи исследования", "ВВЕДЕНИЕ", 2)

    # Left top: Goal (Accent Deep Blue Bento Card)
    add_bento_card(s2, 0.55, 1.50, 5.20, 2.75, fill_color=DEEP_BLUE, border_color=DEEP_BLUE, shadow=True)
    add_badge(s2, 0.85, 1.78, 1.80, 0.32, "ЦЕЛЬ РАБОТЫ", ACCENT_BLUE, WHITE, 10)
    add_textbox(s2, 0.85, 2.25, 4.60, 1.75,
                "Изучить проекты вечных двигателей, их классификацию и доказать невозможность работы на уровне физики 10 класса.",
                font_size=18, bold=True, color=WHITE, line_spacing=1.32)

    # Left bottom: Relevance + Problem
    add_bento_card(s2, 0.55, 4.45, 5.20, 2.65, fill_color=WHITE, top_accent=CORAL_RED)
    add_badge(s2, 0.85, 4.72, 2.85, 0.32, "АКТУАЛЬНОСТЬ И ПРОБЛЕМА", RED_TINT, RED_DARK, 10)
    add_textbox(s2, 0.85, 5.18, 4.60, 1.70,
                "В сети до сих пор рекламируют «бестопливные генераторы». На чертежах схемы выглядят правдоподобно, но при строгом расчёте всегда нарушают законы физики.",
                font_size=15.5, color=TEXT_DARK, line_spacing=1.3)

    # Right: 5 numbered task cards
    add_bento_card(s2, 6.00, 1.50, 6.78, 5.60, fill_color=WHITE)
    add_badge(s2, 6.30, 1.78, 2.40, 0.32, "5 ЗАДАЧ ПРОЕКТА", BLUE_TINT, BLUE_TINT_DARK, 10)

    tasks = [
        ("01", "Разграничить вечные двигатели (ВД) и ВИЭ"),
        ("02", "Разобрать классификацию: ВД 1, 2, 3 рода и мнимые ВД"),
        ("03", "Найти физические ошибки в исторических схемах"),
        ("04", "Объяснить запреты законами термодинамики и энтропией"),
        ("05", "Рассмотреть научные методы проверки современных фейков"),
    ]
    for i, (num, txt) in enumerate(tasks):
        y = 2.28 + i * 0.92
        add_rect(s2, 6.30, y, 6.18, 0.78, BG_LIGHT, CARD_BORDER, 1.0, rounded=True, radius=0.14)
        add_badge(s2, 6.45, y + 0.16, 0.58, 0.46, num, ACCENT_BLUE, WHITE, 14)
        add_textbox(s2, 7.18, y + 0.08, 5.15, 0.62, txt, font_size=16, bold=False,
                    color=TEXT_DARK, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.15)

    # =========================================================================
    # SLIDE 03: Definition & Comparison Table (VD vs RES)
    # =========================================================================
    s3 = prs.slides.add_slide(blank)
    add_slide_header(s3, "Понятие вечного двигателя и отличие от ВИЭ", "ВВЕДЕНИЕ", 3)

    # Top definition bento strip
    add_bento_card(s3, 0.55, 1.50, 12.23, 1.08, fill_color=WHITE, left_accent=ACCENT_BLUE)
    add_badge(s3, 0.85, 1.66, 2.45, 0.30, "PERPETUUM MOBILE", DEEP_BLUE, WHITE, 10)
    add_textbox(s3, 0.85, 2.02, 11.65, 0.50,
                "Воображаемое устройство, бесконечно совершающее полезную работу без подвода энергии извне или за счёт охлаждения одного тела.",
                font_size=16, bold=False, color=TEXT_DARK)

    # Competitive-style Comparison Table (highlighted contrast columns)
    t3_shp = s3.shapes.add_table(5, 3, Inches(0.55), Inches(2.82), Inches(12.23), Inches(3.25))
    t3 = t3_shp.table
    t3.columns[0].width = Inches(2.63)
    t3.columns[1].width = Inches(4.80)
    t3.columns[2].width = Inches(4.80)

    style_cell(t3.cell(0, 0), "КРИТЕРИЙ", 14, True, WHITE, DEEP_BLUE)
    style_cell(t3.cell(0, 1), "ВЕЧНЫЙ ДВИГАТЕЛЬ (ВД)  —  ЗАПРЕТ", 14, True, WHITE, CORAL_RED)
    style_cell(t3.cell(0, 2), "ВОЗОБНОВЛЯЕМЫЕ ИСТОЧНИКИ (ВИЭ)", 14, True, WHITE, ACCENT_BLUE)

    rows_3 = [
        ("Источник энергии", "Работа «из ничего» или от одного резервуара", "Солнце, Луна (приливы), ветер, недра Земли"),
        ("Примеры систем", "Колесо Бхаскары II, зеромотор, «БТГ»", "ГЭС, ветрогенераторы, солнечные панели"),
        ("Значение КПД", "Заявлен η > 100% или η = 100%", "Реальный КПД всегда η < 100% (потери)"),
        ("Физический статус", "Невозможен — нарушает законы природы", "Реальный преобразователь внешних потоков"),
    ]
    for r, (c0, c1, c2) in enumerate(rows_3, start=1):
        style_cell(t3.cell(r, 0), c0, 14.5, True, TEXT_DARK, WHITE)
        style_cell(t3.cell(r, 1), c1, 14.5, (r == 4), RED_DARK if r == 4 else TEXT_DARK, RED_TINT)
        style_cell(t3.cell(r, 2), c2, 14.5, (r == 4), BLUE_TINT_DARK if r == 4 else TEXT_DARK, BLUE_TINT)

    # Bottom takeaway strip (planets & atoms note)
    add_bento_card(s3, 0.55, 6.26, 12.23, 0.84, fill_color=DEEP_BLUE, border_color=DEEP_BLUE)
    add_textbox(s3, 0.85, 6.36, 11.65, 0.64,
                "Важно: движение планет (инерция в вакууме) и электронов в атоме (постулаты Бора) не являются ВД — они не совершают полезную работу над внешними телами.",
                font_size=14.5, bold=False, color=TEXT_LIGHT, valign=MSO_ANCHOR.MIDDLE)

    # =========================================================================
    # SLIDE 04: Classification + Matplotlib Architectural Pipeline
    # =========================================================================
    s4 = prs.slides.add_slide(blank)
    add_slide_header(s4, "Классификация вечных двигателей", "КЛАССИФИКАЦИЯ", 4)

    # Left: 4 Bento cards
    cards_4 = [
        ("ВД 1 РОДА", "η > 100%", "Работа без затрат энергии. Нарушает закон сохранения энергии.", CORAL_RED, RED_TINT),
        ("ВД 2 РОДА", "Q → A", "Полное превращение тепла одного тела в работу (нарушает 2-е начало).", CORAL_RED, RED_TINT),
        ("ВД 3 РОДА", "0 К / инерция", "Движение без трения (стоп при нагрузке) или охлаждение до 0 К.", CORAL_RED, RED_TINT),
        ("МНИМЫЕ ВД", "Среда", "Часы Кокса, Atmos, «Пьющий утёнок» — работают от перепадов p и T.", ACCENT_BLUE, BLUE_TINT),
    ]
    for i, (t, tag, desc, acc, tint) in enumerate(cards_4):
        y = 1.50 + i * 1.42
        add_bento_card(s4, 0.55, y, 5.45, 1.26, fill_color=WHITE, left_accent=acc)
        add_textbox(s4, 0.80, y + 0.12, 3.2, 0.35, t, font_size=16, bold=True, color=TEXT_DARK)
        add_badge(s4, 4.15, y + 0.12, 1.65, 0.30, tag, tint, RED_DARK if acc == CORAL_RED else BLUE_TINT_DARK, 10)
        add_textbox(s4, 0.80, y + 0.52, 5.0, 0.65, desc, font_size=14, color=TEXT_MUTED, line_spacing=1.2)

    # Right: Architectural pipeline diagram (DPI=300)
    add_bento_card(s4, 6.22, 1.50, 6.56, 5.56, fill_color=WHITE)
    s4.shapes.add_picture(p_s4, Inches(6.30), Inches(1.75), width=Inches(6.40))

    # =========================================================================
    # SLIDE 05: Mechanical & Magnetic Projects + 2 Vector Mechanism Schematics
    # =========================================================================
    s5 = prs.slides.add_slide(blank)
    add_slide_header(s5, "Механические и магнитные проекты", "ИСТОРИЯ И СХЕМЫ", 5)

    # Left card: Bhaskara II + Villard diagram & description
    add_bento_card(s5, 0.55, 1.50, 5.98, 4.25, fill_color=WHITE, top_accent=ACCENT_BLUE)
    s5.shapes.add_picture(p_s5a, Inches(0.75), Inches(1.68), width=Inches(5.55))

    # Right card: Wilkins Magnetic Ramp diagram
    add_bento_card(s5, 6.80, 1.50, 5.98, 4.25, fill_color=WHITE, top_accent=CORAL_RED)
    s5.shapes.add_picture(p_s5b, Inches(7.00), Inches(1.68), width=Inches(5.55))

    # Bottom 3 compact error cards
    err5 = [
        ("ГРАВИТАЦИОННЫЕ КОЛЁСА", "Бхаскара II (1150 г.), Виллар де Оннекур (1235 г.): Mправ = Mлев ⇒ Mрез = 0.", CORAL_RED),
        ("ПОТЕНЦИАЛЬНОСТЬ ПОЛЕЙ", "Работа гравитационного и магнитного полей по замкнутому контуру всегда A = 0.", ACCENT_BLUE),
        ("ТОРМОЖЕНИЕ И ТОКИ ФУКО", "При движении шарика возле магнита возникают вихревые токи Фуко и нагрев.", CORAL_RED),
    ]
    for i, (et, ed, acc) in enumerate(err5):
        x = 0.55 + i * 4.15
        add_bento_card(s5, x, 5.92, 3.93, 1.22, fill_color=RED_TINT if acc == CORAL_RED else BLUE_TINT,
                       border_color=acc, shadow=False)
        add_textbox(s5, x + 0.18, 6.02, 3.57, 0.28, et, font_size=11, bold=True,
                    color=RED_DARK if acc == CORAL_RED else BLUE_TINT_DARK)
        add_textbox(s5, x + 0.18, 6.32, 3.57, 0.75, ed, font_size=13.5, color=TEXT_DARK, line_spacing=1.18)

    # =========================================================================
    # SLIDE 06: Hydraulic, Capillary & Thermal Projects + 2 Vector Schematics
    # =========================================================================
    s6 = prs.slides.add_slide(blank)
    add_slide_header(s6, "Гидравлические, капиллярные и тепловые проекты", "ИСТОРИЯ И СХЕМЫ", 6)

    # Top Left: Fludd Mill schematic
    add_bento_card(s6, 0.55, 1.50, 5.98, 3.85, fill_color=WHITE, top_accent=ACCENT_BLUE)
    s6.shapes.add_picture(p_s6a, Inches(0.75), Inches(1.65), width=Inches(5.55))

    # Top Right: Float Engine schematic
    add_bento_card(s6, 6.80, 1.50, 5.98, 3.85, fill_color=WHITE, top_accent=CORAL_RED)
    s6.shapes.add_picture(p_s6b, Inches(7.00), Inches(1.65), width=Inches(5.55))

    # Bottom 2 cards: Capillary Siphon & Gamgee Zeromotor
    add_bento_card(s6, 0.55, 5.52, 5.98, 1.60, fill_color=WHITE, left_accent=CORAL_RED)
    add_badge(s6, 0.80, 5.68, 2.35, 0.30, "КАПИЛЛЯРНЫЙ СИФОН", RED_TINT, RED_DARK, 10)
    add_textbox(s6, 0.80, 6.08, 5.50, 0.90,
                "Высота подъёма h = 2σ / (ρgr). На срезе загнутой трубки мениск распрямляется и удерживает воду — капля не отрывается.",
                font_size=14, color=TEXT_DARK, line_spacing=1.22)

    add_bento_card(s6, 6.80, 5.52, 5.98, 1.60, fill_color=WHITE, left_accent=CORAL_RED)
    add_badge(s6, 7.05, 5.68, 2.85, 0.30, "ЗЕРОМОТОР ГЭМДЖИ (1881)", RED_TINT, RED_DARK, 10)
    add_textbox(s6, 7.05, 6.08, 5.50, 0.90,
                "Аммиак кипит при −33,4 °C (1 атм). Холодный пар нельзя сконденсировать при +20 °C без затрат работы компрессора на сжатие (8,57 атм).",
                font_size=14, color=TEXT_DARK, line_spacing=1.22)

    # =========================================================================
    # SLIDE 07: Ban on PM1 (Formulas + Horizontal Energy Chart + Institutions)
    # =========================================================================
    s7 = prs.slides.add_slide(blank)
    add_slide_header(s7, "Запрет ВД1: закон сохранения энергии", "ТЕРМОДИНАМИКА", 7)

    # Left 3 formula cards
    add_bento_card(s7, 0.55, 1.50, 5.45, 1.68, fill_color=WHITE, left_accent=ACCENT_BLUE)
    add_textbox(s7, 0.82, 1.65, 4.95, 0.28, "КОЭФФИЦИЕНТ ПОЛЕЗНОГО ДЕЙСТВИЯ", font_size=11, bold=True, color=ACCENT_BLUE)
    add_textbox(s7, 0.82, 1.98, 4.95, 0.55, "η = Aпол / Eзатр < 100%", font_size=26, bold=True, color=DEEP_BLUE)
    add_textbox(s7, 0.82, 2.60, 4.95, 0.40, "Энергия неизбежно уходит на трение, шум и нагрев деталей.", font_size=14, color=TEXT_MUTED)

    add_bento_card(s7, 0.55, 3.38, 5.45, 1.68, fill_color=WHITE, left_accent=DEEP_BLUE)
    add_textbox(s7, 0.82, 3.53, 4.95, 0.28, "ПЕРВОЕ НАЧАЛО ТЕРМОДИНАМИКИ", font_size=11, bold=True, color=ACCENT_BLUE)
    add_textbox(s7, 0.82, 3.86, 4.95, 0.55, "Q = ΔU + A", font_size=28, bold=True, color=TEXT_DARK)
    add_textbox(s7, 0.82, 4.48, 4.95, 0.40, "Обосновано Ю. Майером, Дж. Джоулем и Г. Гельмгольцем.", font_size=14, color=TEXT_MUTED)

    add_bento_card(s7, 0.55, 5.26, 5.45, 1.84, fill_color=RED_TINT, border_color=CORAL_RED, border_pt=1.5)
    add_badge(s7, 0.82, 5.44, 2.75, 0.30, "ВЫВОД ДЛЯ ЗАМКНУТОГО ЦИКЛА", CORAL_RED, WHITE, 10)
    add_textbox(s7, 0.82, 5.82, 4.95, 0.52, "ΔU = 0  ⇒  A = Q", font_size=26, bold=True, color=RED_DARK)
    add_textbox(s7, 0.82, 6.40, 4.95, 0.50, "При Q = 0 совершение работы невозможно (A = 0).", font_size=14.5, bold=True, color=TEXT_DARK)

    # Right top: Energy balance horizontal chart
    add_bento_card(s7, 6.25, 1.50, 6.53, 3.05, fill_color=WHITE)
    s7.shapes.add_picture(p_s7, Inches(6.42), Inches(1.64), width=Inches(6.18))

    # Right bottom: Big KPI 1775 + Patent Offices
    add_bento_card(s7, 6.25, 4.75, 2.15, 2.35, fill_color=DEEP_BLUE, border_color=DEEP_BLUE)
    add_textbox(s7, 6.40, 5.05, 1.85, 0.85, "1775", font_size=44, bold=True, color=WHITE, align=PP_ALIGN.CENTER)
    add_textbox(s7, 6.40, 5.92, 1.85, 0.90, "год отказа\nПарижской\nакадемии наук", font_size=13.5, bold=False,
                color=TEXT_SUB_BLUE, align=PP_ALIGN.CENTER, line_spacing=1.18)

    add_bento_card(s7, 8.58, 4.75, 4.20, 2.35, fill_color=WHITE, top_accent=ACCENT_BLUE)
    add_badge(s7, 8.85, 4.98, 2.40, 0.30, "ПОЗИЦИЯ ПАТЕНТОВ", BLUE_TINT, BLUE_TINT_DARK, 10)
    add_textbox(s7, 8.85, 5.40, 3.70, 1.50,
                "Роспатент и USPTO отклоняют заявки на ВД по критерию промышленной применимости — нарушающие физику механизмы не патентуются.",
                font_size=14.5, color=TEXT_DARK, line_spacing=1.28)

    # =========================================================================
    # SLIDE 08: Ban on PM2 & PM3 (Fixed Carnot Chart + Entropy + 0 K)
    # =========================================================================
    s8 = prs.slides.add_slide(blank)
    add_slide_header(s8, "Запрет ВД2 и ВД3: термодинамика и энтропия", "ТЕРМОДИНАМИКА", 8)

    # Left: Carnot bar chart
    add_bento_card(s8, 0.55, 1.50, 6.35, 5.60, fill_color=WHITE)
    s8.shapes.add_picture(p_s8, Inches(0.72), Inches(1.88), width=Inches(6.00))

    # Right: 3 stacked cards
    add_bento_card(s8, 7.15, 1.50, 5.63, 1.72, fill_color=WHITE, left_accent=ACCENT_BLUE)
    add_badge(s8, 7.42, 1.66, 2.25, 0.30, "ЦИКЛ КАРНО (1824 г.)", BLUE_TINT, BLUE_TINT_DARK, 10)
    add_textbox(s8, 7.42, 2.04, 5.15, 0.42, "ηmax = 1 − T₂ / T₁", font_size=22, bold=True, color=DEEP_BLUE)
    add_textbox(s8, 7.42, 2.52, 5.15, 0.58, "Для циклической работы необходимы нагреватель (T₁) и холодильник (T₂ < T₁).",
                font_size=14, color=TEXT_DARK, line_spacing=1.2)

    add_bento_card(s8, 7.15, 3.42, 5.63, 1.92, fill_color=WHITE, left_accent=DEEP_BLUE)
    add_badge(s8, 7.42, 3.58, 3.10, 0.30, "ЭНТРОПИЯ И ДЕМОН МАКСВЕЛЛА", BLUE_TINT, BLUE_TINT_DARK, 10)
    add_textbox(s8, 7.42, 3.96, 5.15, 0.42, "S = k · ln W   |   ΔS ≥ 0", font_size=20, bold=True, color=TEXT_DARK)
    add_textbox(s8, 7.42, 4.42, 5.15, 0.80, "Измерение скоростей молекул и стирание памяти демона сами требуют энергии и увеличивают энтропию.",
                font_size=14, color=TEXT_DARK, line_spacing=1.2)

    add_bento_card(s8, 7.15, 5.54, 5.63, 1.56, fill_color=RED_TINT, border_color=CORAL_RED, border_pt=1.5)
    add_badge(s8, 7.42, 5.70, 3.10, 0.30, "ТРЕТЬЕ НАЧАЛО (ТЕОРЕМА НЕРНСТА)", CORAL_RED, WHITE, 10)
    add_textbox(s8, 7.42, 6.10, 5.15, 0.85,
                "Охладить холодильник до абсолютного нуля T₂ = 0 К за конечное число шагов невозможно ⇒ η = 100% недостижим.",
                font_size=14.5, bold=True, color=RED_DARK, line_spacing=1.22)

    # =========================================================================
    # SLIDE 09: Modern Pseudoscientific Devices & Verification
    # =========================================================================
    s9 = prs.slides.add_slide(blank)
    add_slide_header(s9, "Современные псевдонаучные устройства и их проверка", "ПРОВЕРКА ФЕЙКОВ", 9)

    # Top-left & Top-right column headers
    add_bento_card(s9, 0.55, 1.50, 5.85, 5.60, fill_color=RED_TINT, border_color=CORAL_RED, border_pt=1.4)
    add_badge(s9, 0.85, 1.72, 2.85, 0.34, "ПСЕВДОНАУЧНЫЕ УСТРОЙСТВА", CORAL_RED, WHITE, 10.5)

    fakes = [
        ("«Бестопливные генераторы» (БТГ)", "Скрытые литий-ионные батареи внутри корпуса или беспроводная подпитка от скрытой катушки."),
        ("Резонансные трансформаторы", "Заявленный «КПД 300%» возникает из-за ошибки бытовых мультиметров на коротких импульсах тока."),
        ("Инерцоиды", "Тележки, якобы едущие за счёт внутренних грузов без опоры (нарушают закон сохранения импульса Δp = 0)."),
    ]
    for i, (ft, fd) in enumerate(fakes):
        y = 2.25 + i * 1.58
        add_rect(s9, 0.85, y, 5.25, 1.38, WHITE, CARD_BORDER, 1.0, rounded=True, radius=0.08)
        add_textbox(s9, 1.08, y + 0.14, 4.80, 0.34, ft, font_size=16, bold=True, color=RED_DARK)
        add_textbox(s9, 1.08, y + 0.52, 4.80, 0.78, fd, font_size=14, color=TEXT_DARK, line_spacing=1.22)

    add_bento_card(s9, 6.65, 1.50, 6.13, 5.60, fill_color=WHITE, border_color=ACCENT_BLUE, border_pt=1.4)
    add_badge(s9, 6.95, 1.72, 2.85, 0.34, "НАУЧНЫЕ МЕТОДЫ ПРОВЕРКИ", ACCENT_BLUE, WHITE, 10.5)

    methods = [
        ("Метод «чёрного ящика» и рентген", "Изоляция от проводов на диэлектрике, взвешивание и просвечивание корпуса для поиска скрытых батарей."),
        ("Осциллограф и ваттметр True RMS", "Измерение реальной мгновенной мощности импульсного тока вместо ошибочного произведения U · I."),
        ("Калориметрический тест (Q = c · m · ΔT)", "Длительный нагрев воды в калориметре: сравнение выделенной теплоты с энергоёмкостью корпуса Eзап."),
    ]
    for i, (mt, md) in enumerate(methods):
        y = 2.25 + i * 1.58
        add_rect(s9, 6.95, y, 5.53, 1.38, BLUE_TINT, CARD_BORDER, 1.0, rounded=True, radius=0.08)
        add_textbox(s9, 7.18, y + 0.14, 5.08, 0.34, mt, font_size=16, bold=True, color=BLUE_TINT_DARK)
        add_textbox(s9, 7.18, y + 0.52, 5.08, 0.78, md, font_size=14, color=TEXT_DARK, line_spacing=1.22)

    # =========================================================================
    # SLIDE 10: Conclusion (Deep Blue Bento Grid)
    # =========================================================================
    s10 = prs.slides.add_slide(blank)
    add_slide_header(s10, "Заключение: основные выводы исследования", "ВЫВОДЫ", 10, dark_mode=True)

    conclusions = [
        ("01", "ВД И ВИЭ", ACCENT_BLUE,
         "Вечные двигатели (работа из ничего или от одного тела) принципиально отличаются от ВИЭ и мнимых ВД, использующих природные потоки энергии."),
        ("02", "ОШИБКИ В ЧЕРТЕЖАХ", ACCENT_BLUE,
         "Во всех исторических проектах не учтены равенство моментов сил (Mправ = Mлев), потенциальность полей (A = 0), трение, работа вталкивания и сжатия пара."),
        ("03", "ЗАПРЕТ ВД1", CORAL_RED,
         "Закон сохранения энергии и 1-е начало термодинамики (Q = ΔU + A): за замкнутый цикл ΔU = 0 ⇒ A = Q, при Q = 0 работа невозможна."),
        ("04", "ЗАПРЕТ ВД2 И ВД3", CORAL_RED,
         "2-е и 3-е начала термодинамики (ηmax = 1 − T₂/T₁ < 1, недостижимость 0 К) и закон неубывания энтропии (ΔS ≥ 0) строго запрещают ВД2 и ВД3."),
    ]
    pos10 = [(0.55, 1.58), (6.78, 1.58), (0.55, 4.42), (6.78, 4.42)]
    for (num, title, acc, body), (x, y) in zip(conclusions, pos10):
        add_rect(s10, x, y, 6.00, 2.58, NAVY_BLUE, STEEL_BLUE, 1.4, rounded=True, radius=0.05)
        add_rect(s10, x + 0.14, y, 5.72, 0.06, acc)
        add_badge(s10, x + 0.28, y + 0.24, 0.56, 0.40, num, acc, WHITE, 13)
        add_textbox(s10, x + 0.98, y + 0.24, 4.75, 0.40, title, font_size=16, bold=True,
                    color=WHITE, valign=MSO_ANCHOR.MIDDLE)
        add_textbox(s10, x + 0.28, y + 0.80, 5.44, 1.60, body, font_size=15.5,
                    color=TEXT_SUB_BLUE, line_spacing=1.28)

    prs.save(out_path)
    print("Saved:", out_path)


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "perpetuum_mobile.pptx")
    build_presentation(out)
