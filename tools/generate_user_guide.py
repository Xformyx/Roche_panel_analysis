#!/usr/bin/env python3
"""Capture Roche_nxt UI screens and build the Korean v2.0.0 user guide PPTX."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT / "docs" / "user-guide"
SCREEN_DIR = DOCS_DIR / "screenshots"
OUTPUT_PPTX = DOCS_DIR / "Roche_nxt_v2.0.0_User_Guide_KO.pptx"
APP_URL = os.environ.get("ROCHE_GUIDE_URL", "http://127.0.0.1:8002/")


def capture_screens() -> None:
    from playwright.sync_api import sync_playwright

    SCREEN_DIR.mkdir(parents=True, exist_ok=True)

    def shot(page, name: str) -> None:
        page.screenshot(path=str(SCREEN_DIR / f"{name}.png"), full_page=False)

    def settle(page, ms: int = 900) -> None:
        page.wait_for_timeout(ms)

    def anonymize_orders(page) -> None:
        page.evaluate(
            """() => {
              document.querySelectorAll('#recentActivityBody tr').forEach((tr, i) => {
                const td = tr.querySelectorAll('td');
                if (td.length >= 4) {
                  td[0].textContent = `DEMO-ORDER-${String(i + 1).padStart(3, '0')}`;
                  td[2].textContent = `DEMO_S${i + 1}`;
                }
              });
              document.querySelectorAll('#dashboardQueueBody tr').forEach((tr, i) => {
                const td = tr.querySelectorAll('td');
                if (td.length >= 4) {
                  td[1].textContent = `DEMO-ORDER-${String(i + 1).padStart(3, '0')}`;
                  td[3].textContent = `DEMO_S${i + 1}`;
                }
              });
              document.querySelectorAll('#orderTableBody tr').forEach((tr, i) => {
                const td = tr.querySelectorAll('td');
                if (td.length >= 6) {
                  td[0].textContent = `DEMO-ORDER-${String(i + 1).padStart(3, '0')}`;
                  if (td[2]) td[2].textContent = '홍길동';
                  if (td[3]) td[3].textContent = `DEMO_S${i + 1}`;
                  if (td[5]) td[5].textContent = `P-${String(i + 1).padStart(6, '0')}`;
                }
              });
              document.querySelectorAll('#caseListBody tr').forEach((tr, i) => {
                const td = tr.querySelectorAll('td');
                if (td.length) td[0].innerHTML = `<strong>홍길동</strong><br><span>P-${String(i + 1).padStart(6, '0')}</span>`;
              });
            }"""
        )

    def prepare_case_detail(page, open_log: bool = False) -> None:
        """Render an anonymized Case with separate Follow-up #1–#3 cards."""
        page.evaluate(
            """async (openLog) => {
              navigateTo('orders', true);
              const data = await apiFetch('/api/cases/case-legacy-s1-s5-s2');
              const realFollowup = data.followups[0];
              const sensitiveNames = [
                realFollowup.sample_name,
                data.baseline && data.baseline.sample_name,
                data.germline && data.germline.sample_name,
                realFollowup.order_name,
                data.baseline && data.baseline.order_name,
                data.germline && data.germline.order_name,
                data.patient_name,
                data.chart_number
              ].filter(Boolean);
              const maskOrder = (order, name, sample) => Object.assign({}, order, {
                order_name: name,
                sample_name: sample,
                patient_name: '홍길동',
                chart_number: 'P-000001'
              });
              if (data.baseline) data.baseline = maskOrder(data.baseline, 'DEMO-BASELINE', 'DEMO_BASELINE_S1');
              if (data.germline) data.germline = maskOrder(data.germline, 'DEMO-GERMLINE', 'DEMO_GERMLINE_S2');
              const states = [
                ['completed', true, true, true],
                ['running', false, false, true],
                ['registered', false, false, false]
              ];
              data.followups = states.map(([status, hasVcf, hasQc, hasLog], index) => Object.assign({}, realFollowup, {
                id: index === 0 ? realFollowup.id : `demo-followup-${index + 1}`,
                followup_sequence: index + 1,
                order_name: `DEMO-FOLLOWUP-${index + 1}`,
                sample_name: `DEMO_FU_S${index + 3}`,
                patient_name: '홍길동',
                chart_number: 'P-000001',
                collected_at: `2026-11-${String(12 + index).padStart(2, '0')}`,
                status,
                has_vcf: hasVcf,
                has_qc: hasQc,
                has_log: hasLog,
                order_type: 'longitudinal',
                panel_type: 'exome',
                service_id: 'lymphoma'
              }));
              data.patient_name = '홍길동';
              data.chart_number = 'P-000001';
              currentCaseId = data.id;
              if (caseDetailTimer) { clearInterval(caseDetailTimer); caseDetailTimer = null; }
              selectedCaseLogOrderId = openLog ? realFollowup.id : '';
              document.getElementById('serviceLandingView').style.display = 'none';
              document.getElementById('orderListView').style.display = 'none';
              document.getElementById('caseListView').style.display = 'none';
              document.getElementById('caseDetailView').style.display = '';
              renderCaseDetail(data);
              if (openLog) {
                await new Promise((resolve) => {
                  const started = Date.now();
                  const timer = setInterval(() => {
                    const current = document.getElementById('caseInlineLogBody');
                    const ready = current && current.textContent && !current.textContent.includes('불러오는 중');
                    if (ready || Date.now() - started > 4000) {
                      clearInterval(timer);
                      resolve();
                    }
                  }, 50);
                });
                const modern = await apiFetch('/api/orders/20261114023646-2d29e5/logs');
                const log = document.getElementById('caseInlineLogBody');
                if (log) {
                  let text = (modern && modern.logs) || '';
                  sensitiveNames.forEach((name) => { text = text.split(name).join('DEMO'); });
                  text = text
                    .replaceAll('/home/ken/Roche_v2', '/work')
                    .replaceAll('/home/ken/Roche_nxt', '/work')
                    .replaceAll('/home/ken/Roche', '/work')
                    .replaceAll('/home/ken', '/work')
                    .replace(/G\\d+[A-Za-z]*_S\\d+/g, 'DEMO_FU_S3')
                    .replace(/G\\d{3,}/g, 'DEMO');
                  const lines = text.split('\\n').filter((line) => line.includes('Submitted process') || line.includes('ERROR'));
                  text = lines.slice(0, 12).join('\\n');
                  log.textContent = text;
                  caseLogCache[realFollowup.id] = text;
                }
              }
            }""",
            open_log,
        )

    def scroll_to(page, selector: str) -> None:
        page.evaluate(
            """(selector) => {
              const content = document.querySelector('.content');
              const target = document.querySelector(selector);
              if (!content || !target) return;
              const top = target.getBoundingClientRect().top
                - content.getBoundingClientRect().top + content.scrollTop;
              content.scrollTop = Math.max(0, top - 16);
            }""",
            selector,
        )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=1,
            locale="ko-KR",
        )
        page = context.new_page()
        page.goto(APP_URL, wait_until="networkidle")
        page.add_style_tag(
            content="""
              *, *::before, *::after {
                animation-duration: 0s !important;
                transition-duration: 0s !important;
                caret-color: transparent !important;
              }
            """
        )
        shot(page, "01_login")

        page.locator("#loginUserId").fill("admin")
        page.locator("#loginPassword").fill("admin1234")
        page.locator("#loginForm button[type='submit']").click()
        page.wait_for_selector("#page-dashboard.active")
        settle(page, 1200)
        anonymize_orders(page)
        shot(page, "02_dashboard")

        page.evaluate("navigateTo('orders')")
        page.wait_for_selector("#serviceCardGrid .service-card")
        settle(page)
        shot(page, "03_service_selection")

        page.evaluate("openAllServicesList()")
        settle(page)
        anonymize_orders(page)
        shot(page, "04_all_orders")

        page.evaluate("showServiceLanding(); openServiceList('lymphoma')")
        settle(page)
        anonymize_orders(page)
        shot(page, "05_lymphoma_somatic")

        page.evaluate("startCaseWizard('somatic')")
        settle(page, 400)
        page.evaluate(
            """() => {
              document.getElementById('case-chart_number').value = 'P-000001';
              document.getElementById('case-patient_name').value = '홍길동';
            }"""
        )
        shot(page, "06_somatic_registration")
        page.evaluate("closeCreateModal(); closeCaseWizard()")

        page.evaluate("startCaseWizard('longitudinal')")
        settle(page, 400)
        page.evaluate(
            """() => {
              document.getElementById('case-chart_number').value = 'P-000001';
              document.getElementById('case-patient_name').value = '홍길동';
              caseWizardStep = 2;
              renderCaseWizardStep();
              document.getElementById('case-primary-order_name').value = 'DEMO-BASELINE';
              document.getElementById('case-primary-sample').value = 'DEMO_BASELINE_S1';
              document.getElementById('case-germline-order_name').value = 'DEMO-GERMLINE';
              document.getElementById('case-germline-sample').value = 'DEMO_GERMLINE_S2';
            }"""
        )
        shot(page, "07_longitudinal_registration")
        page.evaluate("closeCaseWizard()")

        page.evaluate("openLongitudinalCases()")
        settle(page, 1100)
        anonymize_orders(page)
        shot(page, "08_longitudinal_cases")

        case_id = "case-legacy-s1-s5-s2"
        baseline_id = "20261114023646-2d29e5"
        page.set_viewport_size({"width": 1440, "height": 1100})
        prepare_case_detail(page)
        settle(page, 500)
        scroll_to(page, ".followup-section")
        settle(page, 300)
        shot(page, "09_case_detail")

        prepare_case_detail(page, open_log=True)
        settle(page, 400)
        scroll_to(page, ".case-inline-log")
        settle(page, 300)
        shot(page, "10_case_log")
        page.set_viewport_size({"width": 1440, "height": 900})

        page.evaluate("selectedCaseLogOrderId=''; if (caseDetailTimer) { clearInterval(caseDetailTimer); caseDetailTimer = null; }")
        prepare_case_detail(page)
        settle(page, 300)
        page.evaluate(f"openFollowupModal('{case_id}')")
        settle(page, 500)
        page.evaluate(
            """() => {
              const values = {
                'followup-order_name':'DEMO-FOLLOWUP-1',
                'followup-sample':'DEMO_FU_S3',
                'followup-collected-at':'2026-11-15'
              };
              Object.entries(values).forEach(([id, value]) => {
                const el = document.getElementById(id);
                if (el) el.value = value;
              });
            }"""
        )
        shot(page, "11_followup_registration")
        page.evaluate("closeFollowupModal()")

        page.evaluate(f"openQC('{baseline_id}')")
        page.wait_for_selector("#qcSummary .qc-kpi")
        settle(page, 700)
        shot(page, "12_qc_report")
        page.evaluate("closeQC()")

        page.evaluate(f"openReview('{baseline_id}')")
        settle(page, 1300)
        shot(page, "13_result_review")
        page.evaluate("closeReview()")

        page.evaluate("navigateTo('setup')")
        settle(page, 900)
        page.evaluate("switchSetupTab('resources')")
        settle(page, 400)
        shot(page, "14_settings_resources")

        page.evaluate("switchSetupTab('general')")
        settle(page, 400)
        shot(page, "15_settings_general")

        page.evaluate("switchSetupTab('services')")
        settle(page, 700)
        shot(page, "16_settings_services")

        page.evaluate("openServiceEditor('lymphoma')")
        settle(page, 400)
        shot(page, "17_lymphoma_service_editor")
        page.evaluate("closeServiceEditor()")

        page.evaluate("switchSetupTab('baseline')")
        settle(page, 400)
        shot(page, "18_settings_exome")

        page.evaluate("switchSetupTab('longitudinal')")
        settle(page, 400)
        shot(page, "19_settings_longitudinal")

        page.evaluate("navigateTo('users')")
        settle(page, 700)
        page.evaluate(
            """() => {
              document.querySelectorAll('#usersTableBody tr').forEach((tr, i) => {
                const td = tr.querySelectorAll('td');
                if (td.length >= 5) {
                  td[0].textContent = i === 0 ? 'admin' : `user${i}`;
                  td[1].textContent = i === 0 ? '관리자' : `사용자 ${i}`;
                  td[2].textContent = '검사실';
                  td[3].textContent = '010-0000-0000';
                  td[4].textContent = `user${i}@example.org`;
                }
              });
            }"""
        )
        shot(page, "20_users")
        browser.close()


def build_pptx() -> None:
    from PIL import Image
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.util import Inches, Pt

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    navy = RGBColor(15, 23, 42)
    slate = RGBColor(71, 85, 105)
    muted = RGBColor(100, 116, 139)
    blue = RGBColor(37, 99, 235)
    light_blue = RGBColor(219, 234, 254)
    bg = RGBColor(241, 245, 249)
    white = RGBColor(255, 255, 255)
    green = RGBColor(15, 159, 143)
    amber = RGBColor(235, 151, 0)
    border = RGBColor(226, 232, 240)
    font = "맑은 고딕"

    def add_text(slide, text, x, y, w, h, size=20, color=navy, bold=False,
                 align=PP_ALIGN.LEFT, valign=MSO_ANCHOR.TOP):
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = box.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.vertical_anchor = valign
        p = tf.paragraphs[0]
        p.text = text
        p.alignment = align
        run = p.runs[0]
        run.font.name = font
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color
        return box

    def add_footer(slide, page_no):
        add_text(slide, f"Roche_nxt v2.0.0 User Guide  |  {page_no:02d}",
                 0.55, 7.12, 12.2, 0.2, 8, muted, align=PP_ALIGN.RIGHT)

    def add_header(slide, title, subtitle, page_no):
        add_text(slide, title, 0.6, 0.32, 8.9, 0.45, 24, navy, True)
        add_text(slide, subtitle, 0.62, 0.82, 11.8, 0.28, 10.5, muted)
        line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.6), Inches(1.14), Inches(12.1), Inches(0.025))
        line.fill.solid()
        line.fill.fore_color.rgb = border
        line.line.fill.background()
        add_footer(slide, page_no)

    def add_bullets(slide, bullets, x, y, w, h, size=14):
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = box.text_frame
        tf.clear()
        tf.word_wrap = True
        for i, item in enumerate(bullets):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.text = item
            p.level = 0
            p.font.name = font
            p.font.size = Pt(size)
            p.font.color.rgb = slate
            p.space_after = Pt(8)
            p.text = "• " + item
        return box

    def add_image(slide, filename, x, y, w, h):
        path = SCREEN_DIR / filename
        frame = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
        frame.fill.solid()
        frame.fill.fore_color.rgb = white
        frame.line.color.rgb = border
        frame.line.width = Pt(1)
        if not path.exists():
            add_text(slide, f"Screenshot missing\n{filename}", x, y + h / 2 - 0.3, w, 0.6, 12, muted, align=PP_ALIGN.CENTER)
            return
        with Image.open(path) as im:
            iw, ih = im.size
        scale = min((w - 0.08) / iw, (h - 0.08) / ih)
        pw, ph = iw * scale, ih * scale
        slide.shapes.add_picture(
            str(path),
            Inches(x + (w - pw) / 2),
            Inches(y + (h - ph) / 2),
            width=Inches(pw),
            height=Inches(ph),
        )

    def guide_slide(title, subtitle, image, bullets, page_no, note=None):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = bg
        add_header(slide, title, subtitle, page_no)
        add_image(slide, image, 0.58, 1.35, 8.65, 5.5)
        card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(9.48), Inches(1.35), Inches(3.25), Inches(5.5))
        card.fill.solid()
        card.fill.fore_color.rgb = white
        card.line.color.rgb = border
        add_text(slide, "사용 방법", 9.75, 1.65, 2.7, 0.35, 15, blue, True)
        add_bullets(slide, bullets, 9.72, 2.08, 2.72, 3.8, 12.5)
        if note:
            n = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(9.72), Inches(5.92), Inches(2.7), Inches(0.62))
            n.fill.solid()
            n.fill.fore_color.rgb = light_blue
            n.line.fill.background()
            add_text(slide, note, 9.87, 6.03, 2.4, 0.38, 9.2, blue, True)
        return slide

    # 1. Cover
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = navy
    accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.18), prs.slide_height)
    accent.fill.solid()
    accent.fill.fore_color.rgb = blue
    accent.line.fill.background()
    add_text(slide, "Roche_nxt", 0.95, 1.35, 6.8, 0.75, 34, white, True)
    add_text(slide, "User Guide", 0.95, 2.15, 6.8, 0.75, 30, RGBColor(147, 197, 253), True)
    add_text(slide, "서비스 선택부터 오더 등록·분석·QC·결과 확인까지", 0.98, 3.05, 7.6, 0.5, 16, RGBColor(203, 213, 225))
    add_text(slide, "Version 2.0.0  |  2026.11", 0.98, 6.35, 5.2, 0.3, 11, RGBColor(148, 163, 184))
    add_image(slide, "03_service_selection.png", 8.2, 1.05, 4.35, 5.45)

    # 2. Workflow overview
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = bg
    add_header(slide, "일반 Workflow", "분석 업무는 서비스 선택 → 오더 등록 → 실행 → QC/결과 확인 순서로 진행합니다.", 2)
    stages = [
        ("1", "로그인", "계정으로 접속"),
        ("2", "서비스 선택", "패널 선택"),
        ("3", "오더 등록", "FASTQ·BED 확인"),
        ("4", "분석 실행", "Queue 자동 처리"),
        ("5", "QC 확인", "Downsampling 포함"),
        ("6", "결과 검토", "Variant·IGV"),
    ]
    for i, (num, title, desc) in enumerate(stages):
        x = 0.72 + i * 2.05
        c = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(2.0), Inches(1.72), Inches(1.65))
        c.fill.solid()
        c.fill.fore_color.rgb = white
        c.line.color.rgb = border
        add_text(slide, num, x + 0.12, 2.12, 0.38, 0.38, 15, white, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
        circle = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x + 0.12), Inches(2.12), Inches(0.38), Inches(0.38))
        circle.fill.solid()
        circle.fill.fore_color.rgb = blue
        circle.line.fill.background()
        add_text(slide, num, x + 0.12, 2.115, 0.38, 0.38, 12, white, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
        add_text(slide, title, x + 0.16, 2.63, 1.4, 0.35, 14, navy, True, PP_ALIGN.CENTER)
        add_text(slide, desc, x + 0.12, 3.07, 1.48, 0.28, 9.5, muted, align=PP_ALIGN.CENTER)
        if i < len(stages) - 1:
            add_text(slide, "→", x + 1.75, 2.63, 0.28, 0.3, 16, blue, True, PP_ALIGN.CENTER)
    flow = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.9), Inches(4.35), Inches(11.55), Inches(1.4))
    flow.fill.solid()
    flow.fill.fore_color.rgb = white
    flow.line.color.rgb = border
    add_text(slide, "Lymphoma Longitudinal", 1.18, 4.66, 2.1, 0.3, 14, blue, True)
    add_text(slide, "Baseline cfDNA + Germline Blood → 초기 분석 완료 → Follow-up cfDNA #1, #2, #3", 3.15, 4.61, 8.6, 0.4, 16, navy, True)
    add_text(slide, "Follow-up은 Baseline과 Germline이 모두 완료된 Case에서만 등록할 수 있습니다.", 3.16, 5.15, 8.6, 0.3, 10.5, muted)
    add_footer(slide, 2)

    guide_slide("로그인", "발급받은 사용자 ID와 비밀번호로 접속합니다.", "01_login.png",
                ["사용자 ID와 비밀번호 입력", "최초 로그인 사용자는 비밀번호 변경", "권한에 따라 사용자 관리·설정 변경 범위가 달라짐"], 3,
                "비밀번호는 공동 사용하지 않습니다.")
    guide_slide("대시보드", "전체 오더 상태, 실행 대기열, 서버 리소스와 최근 활동을 한 화면에서 확인합니다.", "02_dashboard.png",
                ["상단 카드에서 전체·실행 중·대기·실패·완료 확인", "분석 대기열은 슬롯이 비면 자동 시작", "CPU·메모리·FASTQ/BAM 디스크 사용량 확인", "최근 활동에서 서비스와 상태 확인"], 4)
    guide_slide("오더 관리 · 서비스 선택", "업무를 시작할 패널(서비스)을 먼저 선택합니다.", "03_service_selection.png",
                ["Hematology, Lymphoma, BRCA, Hereditary 등 선택", "서비스 카드에서 해당 오더 목록으로 이동", "우측 상단 ‘전체 목록’은 모든 서비스 오더를 통합 조회"], 5)
    guide_slide("전체 오더 목록", "서비스를 넘나들며 상태와 결과를 빠르게 검색·필터링합니다.", "04_all_orders.png",
                ["서비스 빠른 필터를 체크하여 대상 서비스 선택", "등록·실행 중·완료·실패 상태 필터 사용", "검색창에서 오더명·환자·샘플·차트번호 검색", "행을 클릭하면 하단 오더 정보와 실행 로그 확인"], 6)
    guide_slide("Lymphoma · Somatic 오더", "Lymphoma는 Somatic 단일 오더와 Longitudinal Case를 분리해 관리합니다.", "05_lymphoma_somatic.png",
                ["‘Somatic 오더’에서 단일 cfDNA 분석 관리", "‘Longitudinal 오더’에서 환자 Case 단위 관리", "오더 등록 버튼은 현재 선택한 분석 방식에 맞게 동작"], 7)
    guide_slide("Somatic 분석 등록", "혈장 cfDNA 한 건을 단일 Somatic 오더로 등록합니다.", "06_somatic_registration.png",
                ["환자 정보는 필요한 경우 입력", "오더명·샘플명과 R1/R2 FASTQ 선택", "서비스 Preset의 Reference·BED·QC 값 확인", "등록 후 목록에서 ‘분석 실행’ 선택"], 8)
    guide_slide("Longitudinal 초기 등록", "처음부터 Longitudinal로 결정한 환자는 Baseline과 Germline을 함께 등록합니다.", "07_longitudinal_registration.png",
                ["환자명과 차트번호는 필수", "Baseline: 최초 cfDNA Somatic 검체", "Germline: Blood 검체", "두 검체는 독립 오더로 분석되지만 동일 Case에 연결"], 9,
                "Baseline + Germline을 먼저 완료합니다.")
    guide_slide("Longitudinal Case 목록", "환자별 초기 분석과 Follow-up 진행 상황을 회차별로 확인합니다.", "08_longitudinal_cases.png",
                ["Baseline·Germline 상태를 각각 확인", "Follow-up #1~#3 등록/분석 상태 확인", "준비 상태가 ‘Follow-up 등록 가능’인지 확인", "환자 행을 클릭해 Case 상세로 이동"], 10)
    guide_slide("Longitudinal Case 상세", "Baseline, Germline과 Follow-up #1~#3을 각각 별도의 카드로 관리합니다.", "09_case_detail.png",
                ["Follow-up 등록 시 #1, #2, #3 카드가 각각 생성", "각 카드에서 오더 정보와 결과 다운로드 확인", "실행, 중지, Resume, QC, Review, 삭제 수행", "카드를 클릭하면 해당 분석 로그가 펼쳐짐"], 11,
                "최대 3회까지 회차별로 추적합니다.")
    guide_slide("Follow-up cfDNA 등록", "초기 분석이 완료된 기존 Case에 반복 채혈한 cfDNA를 추가합니다.", "11_followup_registration.png",
                ["해당 환자의 Case 상세에서 등록", "Follow-up 오더명·샘플명·채혈일 입력", "R1/R2 FASTQ 선택", "최대 3회까지 회차가 자동 부여됨"], 12,
                "독립 Follow-up 오더는 등록하지 않습니다.")
    guide_slide("분석 실행과 로그", "Baseline, Germline, Follow-up 카드에서 같은 방식으로 실행하고 로그를 확인합니다.", "10_case_log.png",
                ["각 카드의 실행 버튼으로 해당 회차만 시작", "실행 중에는 진행 표시와 중지 버튼 표시", "카드를 다시 클릭하면 파이프라인 로그를 접음", "로그 텍스트 선택 시 복사하고 필요하면 다운로드"], 13,
                "슬롯이 없으면 Queue에서 자동 시작됩니다.")
    guide_slide("QC Report", "QC 지표와 Downsampling 적용 여부를 함께 해석합니다.", "12_qc_report.png",
                ["Downsampling 적용 여부와 원본 FASTQ 크기 확인", "원본 대비 사용률·감소율 확인", "Throughput과 Total Reads에서 Original/Downsampled 비교", "Coverage·Depth는 실제 분석 입력 데이터 기준", "탭에서 Coverage·Alignment·Duplicates·UMI 상세 확인"], 14,
                "원본 Coverage는 원본 전체 분석 없이는 산출되지 않습니다.")
    guide_slide("결과 Review", "분석 완료 후 Variant 결과를 필터링하고 상세 정보를 검토합니다.", "13_result_review.png",
                ["Variant 테이블에서 Gene·AF·Effect·Filter 확인", "검색·컬럼 필터로 후보 Variant 축소", "행 선택 후 상세 정보와 IGV 확인", "필요한 결과 파일을 다운로드"], 15)

    # Settings pair slide
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = bg
    add_header(slide, "설정 · 리소스와 데이터 경로", "관리자는 서버 용량, 동시 실행 수, FASTQ/BED/BAM 경로를 관리합니다.", 16)
    add_image(slide, "14_settings_resources.png", 0.58, 1.35, 6.0, 4.9)
    add_image(slide, "15_settings_general.png", 6.75, 1.35, 6.0, 4.9)
    add_text(slide, "리소스 설정", 0.8, 6.38, 2.0, 0.25, 12, blue, True)
    add_text(slide, "CPU·메모리·동시 실행 수를 서버 상황에 맞게 지정합니다.", 2.05, 6.38, 4.2, 0.25, 9.5, slate)
    add_text(slide, "일반 설정", 6.95, 6.38, 2.0, 0.25, 12, green, True)
    add_text(slide, "FASTQ/BED/BAM 경로와 파일 정리 정책을 지정합니다.", 8.15, 6.38, 4.2, 0.25, 9.5, slate)

    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = bg
    add_header(slide, "설정 · 서비스 Preset", "서비스별 Reference, BED, UMI, QC 파라미터를 서비스 수정 화면에서 관리합니다.", 17)
    add_image(slide, "16_settings_services.png", 0.58, 1.35, 5.7, 5.4)
    add_image(slide, "17_lymphoma_service_editor.png", 6.48, 1.35, 6.25, 5.4)
    add_text(slide, "서비스 추가·수정·비활성화 및 노출 순서를 관리합니다.", 0.82, 6.5, 5.2, 0.25, 9.5, slate)
    add_text(slide, "Capture BED·Primary BED·Bait Interval List는 ‘찾기’로 선택합니다.", 6.72, 6.5, 5.6, 0.25, 9.5, slate)

    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = bg
    add_header(slide, "설정 · 분석 파라미터", "전역 Exome/Longitudinal 파라미터는 서비스 Preset의 기본값과 함께 적용됩니다.", 18)
    add_image(slide, "18_settings_exome.png", 0.58, 1.35, 6.0, 5.25)
    add_image(slide, "19_settings_longitudinal.png", 6.75, 1.35, 6.0, 5.25)
    add_text(slide, "값을 변경한 뒤 ‘설정 저장’을 눌러 반영합니다. 기존 완료 오더에는 자동 소급되지 않습니다.", 0.82, 6.7, 11.6, 0.24, 10, amber, True)

    guide_slide("사용자 관리", "관리자는 일반 사용자 계정을 만들고 상태를 관리합니다.", "20_users.png",
                ["사용자 ID·이름 입력 후 계정 생성", "초기 비밀번호는 최초 로그인 시 변경", "퇴사·이동 사용자는 비활성화", "개인 계정을 사용하고 비밀번호를 공유하지 않음"], 19)

    # Final checklist
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = navy
    add_text(slide, "Daily Checklist", 0.8, 0.7, 5.4, 0.6, 28, white, True)
    checklist = [
        ("1", "서비스와 분석 유형 확인", "Somatic / Longitudinal 구분"),
        ("2", "FASTQ·Reference·BED 확인", "R1/R2 pairing과 genome build 일치"),
        ("3", "Queue와 실행 로그 확인", "실패 시 마지막 오류 메시지 확인"),
        ("4", "QC Report 확인", "Downsampling과 Original 비교"),
        ("5", "결과 Review 및 기록", "Variant·IGV·Longitudinal 추이 검토"),
    ]
    for i, (num, title, desc) in enumerate(checklist):
        y = 1.65 + i * 0.95
        circle = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(0.92), Inches(y), Inches(0.52), Inches(0.52))
        circle.fill.solid(); circle.fill.fore_color.rgb = blue; circle.line.fill.background()
        add_text(slide, num, 0.92, y, 0.52, 0.52, 13, white, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
        add_text(slide, title, 1.7, y - 0.02, 4.2, 0.32, 15, white, True)
        add_text(slide, desc, 1.7, y + 0.34, 5.1, 0.28, 10, RGBColor(148, 163, 184))
    add_text(slide, "상태 의미", 7.3, 1.25, 2.2, 0.4, 17, RGBColor(147, 197, 253), True)
    status = [
        ("등록", "분석 실행 전"),
        ("대기", "실행 슬롯을 기다리는 상태"),
        ("실행 중", "Nextflow 파이프라인 수행"),
        ("완료", "QC·결과 확인 가능"),
        ("실패", "로그 확인 후 원인 수정 및 재실행"),
    ]
    for i, (name, desc) in enumerate(status):
        y = 1.85 + i * 0.78
        pill = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(7.3), Inches(y), Inches(1.15), Inches(0.4))
        pill.fill.solid(); pill.fill.fore_color.rgb = [slate, amber, blue, green, RGBColor(220, 38, 38)][i]
        pill.line.fill.background()
        add_text(slide, name, 7.3, y, 1.15, 0.4, 10, white, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
        add_text(slide, desc, 8.7, y + 0.03, 3.5, 0.28, 11, RGBColor(203, 213, 225))
    add_text(slide, "Roche_nxt v2.0.0", 9.4, 6.65, 2.8, 0.3, 11, RGBColor(100, 116, 139), True, PP_ALIGN.RIGHT)

    prs.save(OUTPUT_PPTX)
    print(OUTPUT_PPTX)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--build", action="store_true")
    args = parser.parse_args()
    if not args.capture and not args.build:
        args.capture = args.build = True
    if args.capture:
        capture_screens()
    if args.build:
        build_pptx()


if __name__ == "__main__":
    main()
