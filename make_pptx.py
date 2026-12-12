#!/usr/bin/env python3
"""
ctDNA Followup 판정 결과 해석 가이드 - PowerPoint 생성
"""
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt
import pptx.oxml.ns as nsmap
from lxml import etree
import copy

# ── 색상 팔레트 ──
C_DARK_BLUE   = RGBColor(0x00, 0x30, 0x87)
C_MID_BLUE    = RGBColor(0x00, 0x62, 0xB8)
C_LIGHT_BLUE  = RGBColor(0x00, 0x96, 0xD6)
C_ACCENT_BLUE = RGBColor(0x7E, 0xCF, 0xFF)
C_WHITE       = RGBColor(0xFF, 0xFF, 0xFF)
C_RED         = RGBColor(0xD3, 0x2F, 0x2F)
C_ORANGE      = RGBColor(0xE6, 0x51, 0x00)
C_GREEN_DARK  = RGBColor(0x1B, 0x5E, 0x20)
C_GREEN_MID   = RGBColor(0x2E, 0x7D, 0x32)
C_YELLOW_BG   = RGBColor(0xFF, 0xFB, 0xEA)
C_YELLOW_BD   = RGBColor(0xFF, 0xA0, 0x00)
C_GRAY_BG     = RGBColor(0xF8, 0xF9, 0xFB)
C_GRAY_TEXT   = RGBColor(0x55, 0x55, 0x55)
C_LIGHT_GRAY  = RGBColor(0xE8, 0xED, 0xF5)

prs = Presentation()
prs.slide_width  = Inches(13.33)
prs.slide_height = Inches(7.5)

W = prs.slide_width
H = prs.slide_height

blank_layout = prs.slide_layouts[6]  # completely blank

# ═══════════════════════════════════════════════════════════
# 헬퍼 함수들
# ═══════════════════════════════════════════════════════════

def add_rect(slide, x, y, w, h, fill_color=None, line_color=None, line_width=Pt(0),
             border_color=None):
    # border_color는 line_color의 별칭
    if border_color and not line_color:
        line_color = border_color
    shape = slide.shapes.add_shape(1, x, y, w, h)  # MSO_SHAPE_TYPE.RECTANGLE = 1
    fill = shape.fill
    if fill_color:
        fill.solid()
        fill.fore_color.rgb = fill_color
    else:
        fill.background()
    line = shape.line
    if line_color:
        line.color.rgb = line_color
        line.width = line_width
    else:
        line.fill.background()
    return shape

def add_text_box(slide, text, x, y, w, h,
                 font_size=Pt(14), bold=False, color=C_WHITE,
                 align=PP_ALIGN.LEFT, wrap=True, font_name='Malgun Gothic'):
    txb = slide.shapes.add_textbox(x, y, w, h)
    tf = txb.text_frame
    tf.word_wrap = wrap
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = font_size
    run.font.bold = bold
    run.font.color.rgb = color
    run.font.name = font_name
    return txb

def add_gradient_rect(slide, x, y, w, h, color1, color2):
    """단색으로 대체 (pptx 그라디언트는 복잡)"""
    shape = add_rect(slide, x, y, w, h, fill_color=color1)
    return shape

def header(slide, title, slide_num_text):
    # 헤더 배경
    add_rect(slide, 0, 0, W, Inches(1.0), fill_color=C_DARK_BLUE)
    # 제목
    add_text_box(slide, title, Inches(0.4), Inches(0.15), Inches(11), Inches(0.7),
                 font_size=Pt(24), bold=True, color=C_WHITE)
    # 슬라이드 번호
    add_text_box(slide, slide_num_text, Inches(11.8), Inches(0.3), Inches(1.2), Inches(0.5),
                 font_size=Pt(12), color=RGBColor(0xAA, 0xCC, 0xFF), align=PP_ALIGN.RIGHT)

def card(slide, x, y, w, h, bg_color, border_color=None):
    shape = add_rect(slide, x, y, w, h, fill_color=bg_color,
                     line_color=border_color or bg_color, line_width=Pt(1))
    return shape

def multi_line_text(slide, lines, x, y, w, h,
                    font_size=Pt(13), color=RGBColor(0x33,0x33,0x33),
                    bold_first=False, font_name='Malgun Gothic'):
    txb = slide.shapes.add_textbox(x, y, w, h)
    tf = txb.text_frame
    tf.word_wrap = True
    for i, (txt, bld) in enumerate(lines):
        if i == 0:
            p = tf.paragraphs[0]
        else:
            p = tf.add_paragraph()
        p.space_after = Pt(2)
        run = p.add_run()
        run.text = txt
        run.font.size = font_size
        run.font.bold = bld
        run.font.color.rgb = color
        run.font.name = font_name


# ═══════════════════════════════════════════════════════════
# 슬라이드 1: 표지
# ═══════════════════════════════════════════════════════════
slide1 = prs.slides.add_slide(blank_layout)

# 배경 (전체 파란색)
add_rect(slide1, 0, 0, W, H, fill_color=C_DARK_BLUE)
# 하단 액센트 바
add_rect(slide1, 0, H - Inches(0.5), W, Inches(0.5), fill_color=C_MID_BLUE)
# 대각선 장식 (밝은 파란색 블록)
add_rect(slide1, Inches(9.5), 0, Inches(3.83), H * 0.6,
         fill_color=RGBColor(0x00, 0x50, 0xA0))

# 뱃지
badge = add_rect(slide1, Inches(0.6), Inches(1.5), Inches(5), Inches(0.4),
                 fill_color=RGBColor(0x00, 0x20, 0x60))
add_text_box(slide1, "ctDNA Monitoring  ·  Followup Analysis",
             Inches(0.6), Inches(1.5), Inches(5), Inches(0.4),
             font_size=Pt(11), color=RGBColor(0xAA, 0xCC, 0xFF),
             align=PP_ALIGN.CENTER)

# 메인 타이틀
add_text_box(slide1, "ctDNA Followup 판정 결과",
             Inches(0.6), Inches(2.2), Inches(8.5), Inches(0.9),
             font_size=Pt(40), bold=True, color=C_WHITE)
add_text_box(slide1, "올바른 해석 가이드",
             Inches(0.6), Inches(3.1), Inches(8.5), Inches(0.8),
             font_size=Pt(36), bold=True, color=C_ACCENT_BLUE)

# 부제목
add_text_box(slide1,
             "Monte Carlo 통계 검정 기반 양성/음성 판정의 의미와\n임상적 해석 주의사항",
             Inches(0.6), Inches(4.1), Inches(8.5), Inches(0.9),
             font_size=Pt(16), color=RGBColor(0xCC, 0xDD, 0xFF))

# 로고 텍스트
add_text_box(slide1, "Roche.", Inches(11.3), Inches(0.3), Inches(1.8), Inches(0.5),
             font_size=Pt(26), bold=True, color=C_WHITE)

# 하단 주석
add_text_box(slide1, "Confidential  ·  Internal Use Only  ·  © 2026 Roche Diagnostics Korea",
             Inches(0), H - Inches(0.45), W, Inches(0.4),
             font_size=Pt(10), color=RGBColor(0x88, 0xAA, 0xCC), align=PP_ALIGN.CENTER)


# ═══════════════════════════════════════════════════════════
# 슬라이드 2: 핵심 질문 — 잘못된 해석 vs 올바른 해석
# ═══════════════════════════════════════════════════════════
slide2 = prs.slides.add_slide(blank_layout)
add_rect(slide2, 0, 0, W, H, fill_color=RGBColor(0xF5, 0xF8, 0xFF))
header(slide2, "가장 중요한 질문 하나", "02 / 07")

# ── 왼쪽: 잘못된 해석 ──
LEFT_X = Inches(0.4)
BOX_Y  = Inches(1.3)
BOX_W  = Inches(5.8)
BOX_H  = Inches(3.2)

add_rect(slide2, LEFT_X, BOX_Y, BOX_W, BOX_H,
         fill_color=RGBColor(0xFF, 0xF0, 0xF0),
         border_color=RGBColor(0xFF, 0xB3, 0xB3), line_width=Pt(2))

add_text_box(slide2, "❌  잘못된 해석", LEFT_X + Inches(0.2), BOX_Y + Inches(0.2),
             BOX_W - Inches(0.4), Inches(0.4),
             font_size=Pt(16), bold=True, color=C_RED)

add_text_box(slide2, 'p-value = 0.00001',
             LEFT_X + Inches(0.3), BOX_Y + Inches(0.8), BOX_W - Inches(0.6), Inches(0.5),
             font_size=Pt(20), bold=True, color=RGBColor(0x99, 0x00, 0x00))

add_text_box(slide2, '"ctDNA가 있을 확률이 99.999%이다"',
             LEFT_X + Inches(0.2), BOX_Y + Inches(1.5), BOX_W - Inches(0.4), Inches(0.8),
             font_size=Pt(17), color=RGBColor(0x55, 0x00, 0x00))

add_text_box(slide2, "⚠  이렇게 해석하면 안 됩니다",
             LEFT_X + Inches(0.2), BOX_Y + Inches(2.6), BOX_W - Inches(0.4), Inches(0.4),
             font_size=Pt(13), bold=True, color=C_RED)

# ── 오른쪽: 올바른 해석 ──
RIGHT_X = Inches(7.1)

add_rect(slide2, RIGHT_X, BOX_Y, BOX_W, BOX_H,
         fill_color=RGBColor(0xE8, 0xF8, 0xEF),
         border_color=RGBColor(0xA8, 0xDF, 0xC0), line_width=Pt(2))

add_text_box(slide2, "✅  올바른 해석", RIGHT_X + Inches(0.2), BOX_Y + Inches(0.2),
             BOX_W - Inches(0.4), Inches(0.4),
             font_size=Pt(16), bold=True, color=C_GREEN_DARK)

add_text_box(slide2, 'p-value = 0.00001',
             RIGHT_X + Inches(0.3), BOX_Y + Inches(0.8), BOX_W - Inches(0.6), Inches(0.5),
             font_size=Pt(20), bold=True, color=RGBColor(0x00, 0x60, 0x20))

add_text_box(slide2, '"ctDNA가 없어도 이런 결과가\n우연히 나올 확률이 0.001%이다"',
             RIGHT_X + Inches(0.2), BOX_Y + Inches(1.5), BOX_W - Inches(0.4), Inches(1.0),
             font_size=Pt(17), color=RGBColor(0x00, 0x40, 0x10))

add_text_box(slide2, "✓  통계적 증거의 '강도'를 나타냅니다",
             RIGHT_X + Inches(0.2), BOX_Y + Inches(2.6), BOX_W - Inches(0.4), Inches(0.4),
             font_size=Pt(13), bold=True, color=C_GREEN_DARK)

# ── 하단 경고 박스 ──
WARN_Y = Inches(4.8)
add_rect(slide2, Inches(0.4), WARN_Y, W - Inches(0.8), Inches(1.5),
         fill_color=RGBColor(0xFF, 0xF3, 0xCD),
         border_color=C_YELLOW_BD, line_width=Pt(3))
# 왼쪽 색 바
add_rect(slide2, Inches(0.4), WARN_Y, Inches(0.15), Inches(1.5), fill_color=C_YELLOW_BD)

add_text_box(slide2,
             "p-value는 \"ctDNA가 있을 확률\"이 아닙니다.\n"
             "\"귀무가설(ctDNA 없음)이 참일 때, 현재 관측 이상의 결과가 나올 확률\"입니다.\n"
             "통계적 증거의 강도를 나타낼 뿐, 직접적인 존재 확률이 아닙니다.",
             Inches(0.7), WARN_Y + Inches(0.15), W - Inches(1.3), Inches(1.2),
             font_size=Pt(13), color=RGBColor(0x44, 0x33, 0x00))


# ═══════════════════════════════════════════════════════════
# 슬라이드 3: Monte Carlo 계산 방법
# ═══════════════════════════════════════════════════════════
slide3 = prs.slides.add_slide(blank_layout)
add_rect(slide3, 0, 0, W, H, fill_color=RGBColor(0xF5, 0xF8, 0xFF))
header(slide3, "Monte Carlo 검정 — 어떻게 계산되나?", "03 / 07")

# STEP 박스 4개
steps = [
    ("STEP 1", "환자 샘플 측정", "Reporter 위치에서\n실제 Alt Read 수 = X"),
    ("STEP 2", "시뮬레이션 10,000회", "\"ctDNA 없음\" 가정 하에\n랜덤 Alt Read Y₁...Y₁₀₀₀₀ 생성"),
    ("STEP 3", "p-value 계산", "Yᵢ ≥ X 인 횟수\n÷ 10,000"),
    ("STEP 4", "판정", "p < 0.001 → 양성\np ≥ 0.001 → 음성"),
]

STEP_Y = Inches(1.2)
STEP_H = Inches(1.8)
STEP_W = Inches(2.8)
GAP    = Inches(0.5)
START_X = Inches(0.4)

for i, (label, title, desc) in enumerate(steps):
    sx = START_X + i * (STEP_W + GAP)
    # 박스
    add_rect(slide3, sx, STEP_Y, STEP_W, STEP_H,
             fill_color=RGBColor(0xE8, 0xF4, 0xFF),
             border_color=C_MID_BLUE, line_width=Pt(2))
    # 단계 레이블
    add_text_box(slide3, label, sx + Inches(0.1), STEP_Y + Inches(0.1),
                 STEP_W - Inches(0.2), Inches(0.3),
                 font_size=Pt(11), color=RGBColor(0x88, 0x88, 0x88))
    # 제목
    add_text_box(slide3, title, sx + Inches(0.1), STEP_Y + Inches(0.4),
                 STEP_W - Inches(0.2), Inches(0.5),
                 font_size=Pt(14), bold=True, color=C_DARK_BLUE)
    # 설명
    add_text_box(slide3, desc, sx + Inches(0.15), STEP_Y + Inches(0.95),
                 STEP_W - Inches(0.3), Inches(0.8),
                 font_size=Pt(12), color=C_GRAY_TEXT)
    # 화살표 (마지막 제외)
    if i < 3:
        ax = sx + STEP_W + Inches(0.1)
        add_text_box(slide3, "→", ax, STEP_Y + Inches(0.65), GAP - Inches(0.1), Inches(0.5),
                     font_size=Pt(28), color=C_MID_BLUE, align=PP_ALIGN.CENTER)

# 수식 박스
FML_Y = Inches(3.3)
add_rect(slide3, Inches(0.4), FML_Y, W - Inches(0.8), Inches(0.9),
         fill_color=RGBColor(0x0D, 0x1B, 0x4B))
add_text_box(slide3,
             "p-value  =  count(Yᵢ ≥ X)  /  n_sim",
             Inches(0.6), FML_Y + Inches(0.05), W - Inches(1.2), Inches(0.5),
             font_size=Pt(20), bold=True, color=C_ACCENT_BLUE, align=PP_ALIGN.CENTER)
add_text_box(slide3,
             "n_sim = 10,000  →  최솟값 = 0.0001   |   n_sim = 100,000  →  최솟값 = 0.00001",
             Inches(0.6), FML_Y + Inches(0.55), W - Inches(1.2), Inches(0.35),
             font_size=Pt(11), color=RGBColor(0x7E, 0xCF, 0xFF), align=PP_ALIGN.CENTER)

# 하단 카드 2개
CARD_Y = Inches(4.5)
CARD_H = Inches(2.4)
CARD_W = Inches(6.0)

add_rect(slide3, Inches(0.4), CARD_Y, CARD_W, CARD_H,
         fill_color=RGBColor(0xE8, 0xF4, 0xFF),
         border_color=RGBColor(0xB3, 0xD9, 0xFF), line_width=Pt(1))
add_text_box(slide3, "🔬  사용 패키지",
             Inches(0.6), CARD_Y + Inches(0.15), CARD_W - Inches(0.4), Inches(0.35),
             font_size=Pt(13), bold=True, color=C_DARK_BLUE)
add_text_box(slide3,
             "ctDNAtools  test_ctDNA() 함수를 사용하며\n"
             "Roche AVENIO 파이프라인에서 자동 계산됩니다.",
             Inches(0.6), CARD_Y + Inches(0.6), CARD_W - Inches(0.4), Inches(1.0),
             font_size=Pt(13), color=C_GRAY_TEXT)

add_rect(slide3, Inches(6.9), CARD_Y, CARD_W, CARD_H,
         fill_color=RGBColor(0xFF, 0xF4, 0xE6),
         border_color=RGBColor(0xFF, 0xD1, 0x99), line_width=Pt(1))
add_text_box(slide3, "⚠  n_sim 한계",
             Inches(7.1), CARD_Y + Inches(0.15), CARD_W - Inches(0.4), Inches(0.35),
             font_size=Pt(13), bold=True, color=C_ORANGE)
add_text_box(slide3,
             "n_sim = 10,000일 때 최솟값은 0.0001입니다.\n"
             "신호가 아무리 강해도 이 값보다 작아질 수 없어\n"
             "모든 강한 신호가 같은 p-value로 보입니다.",
             Inches(7.1), CARD_Y + Inches(0.6), CARD_W - Inches(0.4), Inches(1.2),
             font_size=Pt(13), color=C_GRAY_TEXT)


# ═══════════════════════════════════════════════════════════
# 슬라이드 4: 현재 4개 샘플 결과
# ═══════════════════════════════════════════════════════════
slide4 = prs.slides.add_slide(blank_layout)
add_rect(slide4, 0, 0, W, H, fill_color=RGBColor(0xF5, 0xF8, 0xFF))
header(slide4, "현재 Followup 4개 샘플 — 판정 결과 비교", "04 / 07")

# 테이블 헤더
TABLE_Y = Inches(1.2)
ROW_H   = Inches(0.8)
COL_X   = [Inches(0.3), Inches(3.4), Inches(5.0), Inches(6.4), Inches(8.0), Inches(10.5)]
COL_W   = [Inches(3.0), Inches(1.5), Inches(1.3), Inches(1.5), Inches(2.4),  Inches(2.5)]
HEADERS = ["샘플 ID", "p-value", "Threshold", "판정", "Fold Enrichment", "신뢰도"]

# 헤더 행
for i, (hx, hw, ht) in enumerate(zip(COL_X, COL_W, HEADERS)):
    add_rect(slide4, hx, TABLE_Y, hw, ROW_H, fill_color=C_DARK_BLUE)
    add_text_box(slide4, ht, hx + Inches(0.1), TABLE_Y + Inches(0.2),
                 hw - Inches(0.2), Inches(0.5),
                 font_size=Pt(13), bold=True, color=C_WHITE)

# 데이터 행
samples = [
    ("G8650-FOLLOWUP-1", "0.0001", "0.001", "양성", 14.1, "높음 ✓",
     C_RED, C_GREEN_DARK, RGBColor(0xE8,0xFF,0xEE)),
    ("G8660-FOLLOWUP-1", "0.0001", "0.001", "양성", 8.5, "높음 ✓",
     C_RED, C_GREEN_DARK, C_WHITE),
    ("G8646-FOLLOWUP-1", "0.0001", "0.001", "양성 ⚠", 2.1, "주의 필요",
     C_ORANGE, C_ORANGE, RGBColor(0xFF,0xF8,0xF0)),
    ("G8696-FOLLOWUP-1", "0.0001", "0.001", "양성 ⚠", 1.5, "주의 필요",
     C_ORANGE, C_ORANGE, C_WHITE),
]

for ri, (sid, pv, th, verdict, fe, conf, verdict_color, conf_color, row_bg) in enumerate(samples):
    ry = TABLE_Y + ROW_H + ri * ROW_H
    # 행 배경
    for i, (hx, hw) in enumerate(zip(COL_X, COL_W)):
        add_rect(slide4, hx, ry, hw, ROW_H, fill_color=row_bg,
                 border_color=C_LIGHT_GRAY, line_width=Pt(0.5))

    vals = [sid, pv, th, verdict, "", conf]
    for i, (hx, hw, val) in enumerate(zip(COL_X, COL_W, vals)):
        col = verdict_color if i == 3 else (conf_color if i == 5 else C_GRAY_TEXT)
        bld = i in (0, 3, 5)
        if val:
            add_text_box(slide4, val, hx + Inches(0.1), ry + Inches(0.2),
                         hw - Inches(0.2), Inches(0.5),
                         font_size=Pt(13 if i != 0 else 12), bold=bld, color=col)

    # Fold Enrichment 바 (컬럼 4)
    fe_x = COL_X[4]
    fe_w = COL_W[4]
    max_fe = 15.0
    bar_max_w = fe_w - Inches(1.0)
    bar_w = bar_max_w * (fe / max_fe)
    bar_color = C_RED if fe >= 3 else C_ORANGE
    bar_y = ry + Inches(0.25)
    bar_h = Inches(0.3)
    add_rect(slide4, fe_x + Inches(0.1), bar_y, bar_max_w, bar_h,
             fill_color=RGBColor(0xDD, 0xDD, 0xDD))
    add_rect(slide4, fe_x + Inches(0.1), bar_y, bar_w, bar_h,
             fill_color=bar_color)
    add_text_box(slide4, f"{fe}×",
                 fe_x + bar_max_w + Inches(0.15), ry + Inches(0.2),
                 Inches(0.7), Inches(0.4),
                 font_size=Pt(12), bold=True, color=bar_color)

# 경고 박스
WARN2_Y = Inches(5.0)
add_rect(slide4, Inches(0.3), WARN2_Y, W - Inches(0.6), Inches(1.5) + Inches(0.3),
         fill_color=RGBColor(0xFF, 0xF3, 0xCD),
         border_color=C_YELLOW_BD, line_width=Pt(2))
add_rect(slide4, Inches(0.3), WARN2_Y, Inches(0.15), Inches(1.8), fill_color=C_YELLOW_BD)
add_text_box(slide4,
             "4개 모두 p-value = 0.0001 (최솟값) — n_sim=10,000일 때 도달 가능한 최솟값입니다.\n"
             "즉, 10,000회 시뮬레이션 중 단 1번도 관측값 이상이 나오지 않았음을 의미합니다.\n"
             "Fold Enrichment가 낮은 G8646(2.1×), G8696(1.5×)은 추가 검토가 필요합니다.",
             Inches(0.6), WARN2_Y + Inches(0.15), W - Inches(1.0), Inches(1.4),
             font_size=Pt(13), color=RGBColor(0x44, 0x33, 0x00))


# ═══════════════════════════════════════════════════════════
# 슬라이드 5: 왜 p-value만으로는 부족한가?
# ═══════════════════════════════════════════════════════════
slide5 = prs.slides.add_slide(blank_layout)
add_rect(slide5, 0, 0, W, H, fill_color=RGBColor(0xF5, 0xF8, 0xFF))
header(slide5, "왜 p-value만으로는 부족한가?", "05 / 07")

# 왼쪽 비교 카드
LEFT_CX = Inches(0.4)
CRD_Y   = Inches(1.3)
CRD_W   = Inches(5.5)
CRD_H   = Inches(2.0)

add_rect(slide5, LEFT_CX, CRD_Y, CRD_W, CRD_H,
         fill_color=RGBColor(0xFF, 0xF0, 0xF0),
         border_color=C_RED, line_width=Pt(2))
add_text_box(slide5, "💡  p-value만 보면",
             LEFT_CX + Inches(0.2), CRD_Y + Inches(0.1), CRD_W, Inches(0.4),
             font_size=Pt(14), bold=True, color=C_RED)
add_text_box(slide5,
             "G8650 (14.1×)  →  양성 ✓\nG8696 (1.5×)   →  양성 ⚠\n\n"
             "두 샘플 모두 p = 0.0001  →  구분 불가",
             LEFT_CX + Inches(0.2), CRD_Y + Inches(0.6), CRD_W - Inches(0.4), Inches(1.3),
             font_size=Pt(13), color=C_GRAY_TEXT)

CRD2_Y = CRD_Y + CRD_H + Inches(0.3)
add_rect(slide5, LEFT_CX, CRD2_Y, CRD_W, Inches(2.5),
         fill_color=RGBColor(0xFF, 0xFB, 0xEA),
         border_color=RGBColor(0xFF, 0xE0, 0x66), line_width=Pt(1))
add_text_box(slide5, "📐  Fold Enrichment란?",
             LEFT_CX + Inches(0.2), CRD2_Y + Inches(0.1), CRD_W, Inches(0.4),
             font_size=Pt(14), bold=True, color=RGBColor(0x88, 0x60, 0x00))
add_text_box(slide5,
             "FE = 관측 Alt / (배경률 × Informative Read)\n\n"
             "14.1×  →  배경의 14배  →  강한 종양 신호\n"
             " 1.5×  →  배경의 1.5배  →  기술적 노이즈 범위 가능",
             LEFT_CX + Inches(0.2), CRD2_Y + Inches(0.6), CRD_W - Inches(0.4), Inches(1.8),
             font_size=Pt(13), color=C_GRAY_TEXT)

# 오른쪽: 시각적 비교 (다크 배경)
RIGHT_CX = Inches(6.5)
VIS_W    = Inches(6.5)
VIS_H    = Inches(5.6)
add_rect(slide5, RIGHT_CX, Inches(1.2), VIS_W, VIS_H,
         fill_color=RGBColor(0x0D, 0x1B, 0x4B))
add_text_box(slide5, "시각적 비교 — Fold Enrichment",
             RIGHT_CX + Inches(0.3), Inches(1.35), VIS_W - Inches(0.6), Inches(0.4),
             font_size=Pt(13), color=C_ACCENT_BLUE)

vis_bars = [
    ("G8650", 14.1, "양성 ✓ 신뢰", C_RED,    "높음"),
    ("G8660",  8.5, "양성 ✓ 신뢰", C_RED,    "높음"),
    ("G8646",  2.1, "양성 ⚠ 주의", C_ORANGE, "주의"),
    ("G8696",  1.5, "양성 ⚠ 재검토",C_ORANGE,"주의"),
]
BAR_MAX_W = Inches(4.0)
BAR_H_V   = Inches(0.35)
BAR_START_Y = Inches(2.0)
BAR_GAP     = Inches(1.0)

for i, (name, fe, label, bc, trust) in enumerate(vis_bars):
    by = BAR_START_Y + i * BAR_GAP
    bx = RIGHT_CX + Inches(0.3)
    # 이름
    add_text_box(slide5, f"{name} ({fe}×)",
                 bx, by - Inches(0.25), Inches(2.0), Inches(0.3),
                 font_size=Pt(12), color=C_WHITE)
    # 판정 레이블
    add_text_box(slide5, label,
                 RIGHT_CX + VIS_W - Inches(2.0), by - Inches(0.25), Inches(1.8), Inches(0.3),
                 font_size=Pt(12), bold=True, color=bc, align=PP_ALIGN.RIGHT)
    # 배경 바
    add_rect(slide5, bx, by, BAR_MAX_W, BAR_H_V,
             fill_color=RGBColor(0x33, 0x44, 0x66))
    # 실제 바
    bw = BAR_MAX_W * (fe / 15.0)
    add_rect(slide5, bx, by, bw, BAR_H_V, fill_color=bc)
    # FE 값
    add_text_box(slide5, f"{fe}×",
                 bx + bw + Inches(0.1), by, Inches(0.5), BAR_H_V,
                 font_size=Pt(11), bold=True, color=bc)


# ═══════════════════════════════════════════════════════════
# 슬라이드 6: 올바른 해석 체계 — 2단계 판정
# ═══════════════════════════════════════════════════════════
slide6 = prs.slides.add_slide(blank_layout)
add_rect(slide6, 0, 0, W, H, fill_color=RGBColor(0xF5, 0xF8, 0xFF))
header(slide6, "올바른 해석 체계 — 2단계 판정", "06 / 07")

# 3단계 플로우
flow_items = [
    (C_DARK_BLUE, "1단계\n통계적 유의성",
     "p-value < threshold (0.001)\nMonte Carlo 검정 통과 여부\n\n✓ 통과 → 다음 단계\n✗ 미통과 → 음성"),
    (C_MID_BLUE, "2단계\n신호 강도 확인",
     "Fold Enrichment 기준\n배경 대비 신호 배율\n\n≥ 3×  →  신뢰 가능\n1~3× →  주의 / 재검토"),
    (C_GREEN_DARK, "최종 판정",
     "강한 양성: p<0.001 + FE≥3×\n요주의 양성: p<0.001 + FE<3×\n음성: p≥0.001"),
]

FLW_Y = Inches(1.3)
FLW_H = Inches(2.4)
FLW_W = Inches(3.5)
FLW_GAP = Inches(0.6)

for i, (hdr_color, title, desc) in enumerate(flow_items):
    fx = Inches(0.5) + i * (FLW_W + FLW_GAP)
    # 헤더
    add_rect(slide6, fx, FLW_Y, FLW_W, Inches(0.55), fill_color=hdr_color)
    add_text_box(slide6, title,
                 fx + Inches(0.1), FLW_Y + Inches(0.05), FLW_W - Inches(0.2), Inches(0.45),
                 font_size=Pt(13), bold=True, color=C_WHITE, align=PP_ALIGN.CENTER)
    # 본문
    add_rect(slide6, fx, FLW_Y + Inches(0.55), FLW_W, FLW_H - Inches(0.55),
             fill_color=C_WHITE, border_color=hdr_color, line_width=Pt(2))
    add_text_box(slide6, desc,
                 fx + Inches(0.15), FLW_Y + Inches(0.7), FLW_W - Inches(0.3), FLW_H - Inches(0.8),
                 font_size=Pt(13), color=C_GRAY_TEXT)
    # 화살표
    if i < 2:
        ax = fx + FLW_W + Inches(0.1)
        add_text_box(slide6, "→",
                     ax, FLW_Y + Inches(0.9), FLW_GAP - Inches(0.1), Inches(0.5),
                     font_size=Pt(30), color=C_MID_BLUE, align=PP_ALIGN.CENTER)

# 하단 2개 카드
BTM_Y = Inches(4.1)
BTM_H = Inches(2.9)
BTM_W = Inches(6.0)

add_rect(slide6, Inches(0.5), BTM_Y, BTM_W, BTM_H,
         fill_color=RGBColor(0xE8, 0xF4, 0xFF),
         border_color=RGBColor(0xB3, 0xD9, 0xFF), line_width=Pt(1))
add_text_box(slide6, "📋  White Paper 권고 (MC-12095)",
             Inches(0.7), BTM_Y + Inches(0.15), BTM_W - Inches(0.4), Inches(0.4),
             font_size=Pt(13), bold=True, color=C_DARK_BLUE)
add_text_box(slide6,
             "• pvalue_threshold = 0.001은 예시값 (기관별 보정 권고)\n"
             "• 정상 cfDNA 샘플로 FPR(위양성률) 검증 필요\n"
             "• n_sim ≥ 10,000 권장",
             Inches(0.7), BTM_Y + Inches(0.65), BTM_W - Inches(0.4), Inches(1.8),
             font_size=Pt(13), color=C_GRAY_TEXT)

add_rect(slide6, Inches(7.0), BTM_Y, BTM_W, BTM_H,
         fill_color=RGBColor(0xFF, 0xF4, 0xE6),
         border_color=RGBColor(0xFF, 0xD1, 0x99), line_width=Pt(1))
add_text_box(slide6, "⚠  현재 미충족 항목",
             Inches(7.2), BTM_Y + Inches(0.15), BTM_W - Inches(0.4), Inches(0.4),
             font_size=Pt(13), bold=True, color=C_ORANGE)
add_text_box(slide6,
             "• 정상 cfDNA로 FPR 보정 미시행\n"
             "• Fold Enrichment 2차 기준 없음\n"
             "→ 약한 신호(1.5×, 2.1×)는 위양성 가능성 존재",
             Inches(7.2), BTM_Y + Inches(0.65), BTM_W - Inches(0.4), Inches(1.8),
             font_size=Pt(13), color=C_GRAY_TEXT)


# ═══════════════════════════════════════════════════════════
# 슬라이드 7: 고객 커뮤니케이션 가이드
# ═══════════════════════════════════════════════════════════
slide7 = prs.slides.add_slide(blank_layout)
add_rect(slide7, 0, 0, W, H, fill_color=RGBColor(0xF5, 0xF8, 0xFF))
add_rect(slide7, 0, 0, W, Inches(1.0), fill_color=RGBColor(0x1B, 0x2A, 0x4A))
add_text_box(slide7, "고객 커뮤니케이션 가이드", Inches(0.4), Inches(0.15),
             Inches(11), Inches(0.7), font_size=Pt(24), bold=True, color=C_WHITE)
add_text_box(slide7, "07 / 07", Inches(11.8), Inches(0.3), Inches(1.2), Inches(0.5),
             font_size=Pt(12), color=RGBColor(0xAA, 0xCC, 0xFF), align=PP_ALIGN.RIGHT)

# 상단 3개 아이콘 카드
icon_cards = [
    ("📊", "p-value의 의미",
     "\"ctDNA가 없다고 가정했을 때\n이 결과가 우연일 확률\"입니다.\nctDNA 존재 확률이 아닙니다.",
     C_DARK_BLUE),
    ("📐", "Fold Enrichment 함께 확인",
     "배경 대비 신호 강도도 함께 확인하세요.\n1~2× 수준은 기술적 노이즈와\n구분이 필요합니다.",
     C_MID_BLUE),
    ("🔬", "임상적 맥락 고려",
     "치료 반응, 영상 결과, 이전 분석 결과와\n함께 종합적으로 해석하세요.\n단독 판정 기준으로 사용 불가합니다.",
     C_LIGHT_BLUE),
]

IC_Y = Inches(1.2)
IC_H = Inches(2.3)
IC_W = Inches(3.9)
IC_GAP = Inches(0.3)

for i, (icon, title, desc, bc) in enumerate(icon_cards):
    ix = Inches(0.4) + i * (IC_W + IC_GAP)
    add_rect(slide7, ix, IC_Y, IC_W, Inches(0.08), fill_color=bc)
    add_rect(slide7, ix, IC_Y + Inches(0.08), IC_W, IC_H - Inches(0.08),
             fill_color=C_WHITE, border_color=C_LIGHT_GRAY, line_width=Pt(1))
    add_text_box(slide7, icon,
                 ix + IC_W/2 - Inches(0.3), IC_Y + Inches(0.2), Inches(0.6), Inches(0.6),
                 font_size=Pt(28), align=PP_ALIGN.CENTER)
    add_text_box(slide7, title,
                 ix + Inches(0.15), IC_Y + Inches(0.85), IC_W - Inches(0.3), Inches(0.4),
                 font_size=Pt(13), bold=True, color=bc)
    add_text_box(slide7, desc,
                 ix + Inches(0.15), IC_Y + Inches(1.3), IC_W - Inches(0.3), Inches(0.9),
                 font_size=Pt(12), color=C_GRAY_TEXT)

# Q&A 박스
QA_Y = Inches(3.8)
QA_H = Inches(2.9)
add_rect(slide7, Inches(0.4), QA_Y, W - Inches(0.8), QA_H,
         fill_color=C_WHITE,
         border_color=C_MID_BLUE, line_width=Pt(2))
add_text_box(slide7, "💬  자주 받는 질문 — 모범 답변",
             Inches(0.6), QA_Y + Inches(0.15), W - Inches(1.2), Inches(0.4),
             font_size=Pt(14), bold=True, color=C_DARK_BLUE)

# Q1
add_text_box(slide7, "Q. 4개 모두 양성인데 왜 p-value가 같나요?",
             Inches(0.6), QA_Y + Inches(0.7), Inches(5.8), Inches(0.35),
             font_size=Pt(13), bold=True, color=C_DARK_BLUE)
add_text_box(slide7,
             "시뮬레이션 10,000회 중 단 한 번도 현재 신호 이상이 나오지 않아\n"
             "최솟값(0.0001)에 도달한 것입니다. Fold Enrichment로 추가 평가가 필요합니다.",
             Inches(0.6), QA_Y + Inches(1.1), Inches(5.8), Inches(0.8),
             font_size=Pt(12), color=C_GRAY_TEXT)

# Q2
add_text_box(slide7, "Q. 양성이면 반드시 종양이 있다는 건가요?",
             Inches(7.0), QA_Y + Inches(0.7), Inches(5.8), Inches(0.35),
             font_size=Pt(13), bold=True, color=C_DARK_BLUE)
add_text_box(slide7,
             "통계적으로 우연이 아닐 가능성이 높다는 의미입니다.\n"
             "정상 cfDNA로 위양성률을 보정하지 않은 경우 추가 확인이 필요합니다.",
             Inches(7.0), QA_Y + Inches(1.1), Inches(5.8), Inches(0.8),
             font_size=Pt(12), color=C_GRAY_TEXT)

# 하단 주석
add_text_box(slide7,
             "ctDNAtools R package (test_ctDNA)  ·  White Paper MC-12095 기반  ·  © 2026 Roche Diagnostics Korea",
             Inches(0), H - Inches(0.4), W, Inches(0.35),
             font_size=Pt(10), color=RGBColor(0xAA, 0xAA, 0xAA), align=PP_ALIGN.CENTER)


# ── 저장 ──
OUTPUT = "/tmp/ctdna_pvalue_guide.pptx"
prs.save(OUTPUT)
print(f"✅  저장 완료: {OUTPUT}")
