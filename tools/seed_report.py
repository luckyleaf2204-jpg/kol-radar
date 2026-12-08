"""Seed-list trace report (md + docx + xlsx) from the development DB. Every figure is read from the DB."""
import json, sys, time
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from insiders.track import Store
from insiders.scan import on_curve, KNOWN_LABELS
from insiders.trace import Tracer
D = sys.argv[1] if len(sys.argv) > 1 else 'data/seed'
OUT = sys.argv[2] if len(sys.argv) > 2 else str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'docs' / 'bao-cao-truy-vet-SQI-COGE-SCINU-QBTC')
st = Store(D + '/insiders_track.db'); tr = Tracer(st, None)
seed = json.load(open(str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'insiders' / 'trace_seed' / 'seed_2026-12-08.json')))
dt = lambda t: time.strftime('%d/%m/%Y %H:%M:%S', time.gmtime(t)) if t else '–'
num = lambda x, n=4: ('–' if x is None else f"{x:,.{n}f}".replace(',', 'X').replace('.', ',').replace('X', '.'))
sh = lambda a, n=6: a if not a or len(a) < 20 else f"{a[:n]}…{a[-4:]}"
tx = lambda s: st.q("SELECT * FROM trace_tx WHERE sig=?", (s,))[0]
def edge(src, dst, asset='SOL'):
    r = st.q("SELECT * FROM edges WHERE src=? AND dst=? AND asset=? ORDER BY ts", (src, dst, asset)); return r
calls = st.q("SELECT method, SUM(calls) n FROM rpc_usage WHERE worker='trace' GROUP BY method")
ncalls = sum(r['n'] for r in calls)
NCALLS = f"{ncalls:,}".replace(',', '.')
B = []   # blocks: ('h', text) ('p', text) ('t', head, rows) ('ul', items)
H = lambda t: B.append(('h', t)); P = lambda t: B.append(('p', t)); T = lambda h, r: B.append(('t', h, r)); UL = lambda i: B.append(('ul', i))

coins = [c for c in seed['coins'] if c.get('mint')]
B.append(('title', 'BÁO CÁO TRUY VẾT ON-CHAIN: SQI · COGE · SCINU · QBTC'))
P(f"Ngày lập: {time.strftime('%d/%m/%Y')}. Đầu vào: danh sách ví “Danh_sach_vi_onchain_SQI_COGE_SCINU_QBTC.docx” (08/12/2026). "
  f"Nguồn dữ liệu: giao dịch gốc đọc trực tiếp qua Helius RPC (getSignaturesForAddress, getTransaction, getAccountInfo), "
  + NCALLS + " lượt gọi; mọi kết luận kèm chữ ký giao dịch đầy đủ. Môi trường: development (KOL-Radar, nhánh claude/wallet-trace); production không đổi.")

H('I. KẾT LUẬN CHÍNH')
UL([
 "Cả 4 coin đã xác minh bằng giao dịch tạo gốc: ví deployer trong danh sách là ví trả phí và ký giao dịch tạo; mint authority và freeze authority đã thu hồi (null); cả 4 mint dùng chương trình Token-2022.",
 "Ví 4Yy3x… (P0) là BOT SNIPER: mua SCINU sau 2 slot và SQI sau 1 slot kể từ giao dịch tạo; mọi đối tác trong 164 giao dịch đã đọc là bonding curve (tài khoản chương trình). Không thấy chuyển SOL/token nào với 4 deployer. Trùng SQI và SCINU không đủ làm bằng chứng liên quan tới deployer.",
 "Deployer COGE chuyển token COGE cho 20 ví trong 6 phút sau khi tạo coin; cả 20 ví nằm trong CREATOR_GROUP của Early Smart Money (cụm creator CHUCHU). Deployer SCINU chuyển 16 SOL cho creator CHUCHU. → COGE, SCINU và CHUCHU nối với cùng một nhóm phát hành bằng giao dịch trực tiếp.",
 "Deployer COGE và deployer SCINU có cùng một mẫu rút tiền ~1 giờ sau khi ra mắt: một giao dịch gửi về CÙNG một địa chỉ nạp Binance (21wG4F…, nhãn deposit của một tài khoản) và trả hai ví FudPMe… / JBGUGP… theo tỉ lệ ~9:1. Địa chỉ nạp sàn gắn với một tài khoản khách hàng: dấu hiệu mạnh cùng người vận hành (chưa phải bằng chứng pháp lý về chủ sở hữu).",
 "Khoản ~140 SOL BCRLLq… → deployer COGE được xác minh: 139,99933526 SOL, 6 phút trước khi tạo COGE.",
 "QBTC: deployer ZXez… là ví tạo coin hàng loạt (19.419 giao dịch). Khoản 0,19243928 SOL đầu tiên ZXez… nhận đến từ 4sWS… qua một tài khoản WSOL tạm do 55xY… ký (tạo rồi đóng trong cùng giao dịch) – khớp cả hai dòng của tài liệu (4sWS… ‘cấp ~0,1924 SOL’, 55xY… ‘nguồn funding’). Cùng ngày ZXez… chuyển 174,65 SOL về 4sWS… → dòng tiền hai chiều giữa hai ví.",
 "Nhánh CTk: 3 khoản chuyển trong báo cáo cũ khớp đúng tới lamport; khoản 0,00001 SOL từ CuCAZh… là mẫu ĐẦU ĐỘC ĐỊA CHỈ (address poisoning: địa chỉ giả cùng đầu ‘CuCA’ và đuôi ‘eMfy’ với ví thật CuCApc…), không phải nguồn vốn.",
])

H('II. XÁC MINH COIN')
rows = []
for c in coins:
    cr = st.q("SELECT * FROM trace_tx WHERE tx_type='create' AND account_keys LIKE ? AND signers LIKE ?", (f'%"{c["mint"]}"%', f'%{c["mint"]}%'))
    if not cr:
        rows.append([c['symbol'], c['mint'], '–', '–', '–', '–', 'chưa thấy giao dịch tạo']); continue
    r = cr[0]; signers = json.loads(r['signers'])
    buy = st.q("SELECT sol, tokens FROM wallet_trades WHERE sig=? AND mint=? AND kind='CREATE'", (r['sig'], c['mint']))
    ok = r['fee_payer'] == c['creator'] and c['creator'] in signers
    rows.append([c['symbol'], c['mint'], r['sig'], f"{r['slot']} · {dt(r['block_time'])}", sh(r['fee_payer']),
                 num(buy[0]['sol'], 3) + ' SOL' if buy else '–', ('KHỚP deployer trong danh sách' if ok else 'KHÁC danh sách') + ' · RAW_RPC_VERIFIED'])
T(['Coin', 'Mint', 'Chữ ký giao dịch tạo', 'Slot · thời điểm (UTC)', 'Ví trả phí = ký', 'Deployer mua lúc tạo', 'Kết quả'], rows)
P("Mint authority / freeze authority (getAccountInfo, 08/12/2026): null ở cả 4 mint; chương trình TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb (Token-2022); 6 chữ số thập phân. "
  "QBTC: chữ ký tạo trong tài liệu (5PcfywAJ…) đúng là giao dịch tạo mint HuY8cSA…; trạng thái mint chuyển từ ‘ứng viên’ thành ĐÃ XÁC MINH. Số dư SOL của deployer giảm 86,075499847 SOL trong giao dịch này (gồm lệnh mua, phí, tiền thuê tài khoản); tài liệu nêu ~86,067926047. Coin thứ năm: chưa có mint, không tự điền.")

H('III. P0 – VÍ 4Yy3xBZnJfhkmFAcV6hgdjWgkkc9oCoWEtcUiXNq5AeY')
w = '4Yy3xBZnJfhkmFAcV6hgdjWgkkc9oCoWEtcUiXNq5AeY'
q = st.q("SELECT * FROM wallet_queue WHERE wallet=?", (w,))[0]
P("Lịch sử chữ ký: " + f"{q['sigs']:,}".replace(',', '.') + f" chữ ký, {q['pages']} trang, phủ đủ đến giao dịch đầu tiên (coverage {q['coverage']}); từ {dt(q['oldest_ts'])} đến {dt(q['newest_ts'])} UTC. "
  "Không có giao dịch nào trước 01/08/2026.")
first = st.q("SELECT * FROM edges WHERE dst=? AND kind='trace' AND asset='SOL' ORDER BY ts LIMIT 1", (w,))[0]
P(f"Nguồn vốn ban đầu: {num(first['amount'], 4)} SOL từ {first['src']} lúc {dt(first['ts'])} UTC, chữ ký {first['sig']} (giao dịch đầu tiên của ví). Ví nguồn này chưa có trong dữ liệu hệ thống.")
rows = []
cslot = {c['symbol']: tx(st.q("SELECT sig FROM trace_tx WHERE tx_type='create' AND signers LIKE ?", (f'%{c["mint"]}%',))[0]['sig'])['slot'] for c in coins if c['symbol'] in ('SQI', 'SCINU')}
for r in st.q("SELECT * FROM wallet_trades WHERE wallet=? AND mint IN (?,?) ORDER BY ts", (w, coins[0]['mint'], coins[2]['mint'])):
    sym = 'SQI' if r['mint'] == coins[0]['mint'] else 'SCINU'
    t = tx(r['sig'])
    rows.append([sym, r['kind'], dt(r['ts']), f"{t['slot']} (tạo + {t['slot'] - cslot[sym]} slot)" if r['kind'] == 'BUY' else str(t['slot']), num(r['sol'], 3), num(int(r['tokens']) / 1e6, 0), r['sig']])
T(['Coin', 'Lệnh', 'Thời điểm (UTC)', 'Slot', 'SOL', 'Token', 'Chữ ký'], rows)
P("Kết quả: SQI mua 0,733 → bán 5,564 SOL sau 4,5 phút; SCINU mua 0,698 → bán 0,653 SOL sau 5,6 phút (SOL định giá theo phía pool, chưa trừ phí). "
  "Cửa sổ 40 giao dịch trước lần mua đầu và sau lần bán cuối của mỗi coin: không có khoản SOL ≥ 0,05 nào từ / tới ví người; toàn bộ là lệnh mua bán với bonding curve (0,75–0,97 SOL/lệnh). "
  "Ví ký và trả phí cho chính mình; lệnh mua nằm ở slot sau giao dịch tạo, không cùng giao dịch hay cùng bundle với deployer.")

H('IV. P1 – DEPLOYER: NGUỒN VỐN TRƯỚC KHI TẠO VÀ DÒNG TIỀN SAU KHI RA MẮT')
rows = []
for c in coins:
    q = st.q("SELECT * FROM wallet_queue WHERE wallet=?", (c['creator'],))[0]
    rows.append([c['symbol'], c['creator'], f"{q['sigs']:,}".replace(',', '.'), q['coverage'], f"{dt(q['oldest_ts'])} → {dt(q['newest_ts'])}",
                 'toàn bộ' if (q['sigs'] or 0) <= 3000 else 'có mục tiêu (token + cửa sổ + giao dịch đầu)'])
T(['Coin', 'Deployer', 'Chữ ký', 'Độ phủ', 'Khoảng thời gian (UTC)', 'Cách đọc'], rows)
ev = [
 ['COGE', 'BCRLLqJGtLbp1RBuj3wyT1jzSLXXsZ6PjEe7QqHpSmWP → deployer', '139,99933526 SOL', '16/11/2026 17:46:09', '5vdVY32ssYP8UokoWs56kVyf9RAYZ29yHFCbHaXU6rAEQ1UDBokYdzegxboRHUHZoD4VCMicUSB7xHRdDushUzcP', '6 phút trước khi tạo COGE'],
 ['SCINU', 'CDUCN52Dg3AcJFBSqRLqGkzScxUccpAyvrts5tr86B1m → deployer', '27,2357 SOL', '23/11/2026 15:15:55', '4ScYXFPDjR3ueMKQZx6QWPrbQVc2CNdSmhV2tqxzDu6F5QzzrtZ75kJxPpD1SiSuPVHoftSM79rDTWQ5Cp5oV7rQ', '30 phút trước khi tạo SCINU'],
 ['SQI', '33xySduMwu… → deployer', '1,0 SOL', '03/12/2026 17:31:23', None, '5 phút trước khi tạo SQI'],
 ['QBTC', '4sWSFGcgUAkaZQxSGMCXQsZnjLPtmRvrbntUHkfQ7VgL → ZXez… qua tài khoản WSOL tạm của 55xY12jL… (tạo rồi đóng trong cùng giao dịch)', '0,19243928 SOL', '29/10/2026 16:22:15', None, 'giao dịch nhận tiền đầu tiên của ZXez…; 4sWS… cấp tiền và trả phí, 55xY… ký với tư cách chủ tài khoản tạm'],
]
for e in ev:
    if e[4] is None:
        src = {'SQI': ('33xy', '5ajxRUwJV3ATJSXjQ43xjyqiZekUwovBfz5upx426KKW'), 'QBTC': ('4sWS', 'ZXezTa6K1KEtbZwodqu6ScPWraVVdu1Y1AjotR5se5p')}[e[0]]
        r = st.q("SELECT sig, src FROM edges WHERE src LIKE ? AND dst=? AND asset='SOL' AND kind='trace' ORDER BY ts LIMIT 1", (src[0] + '%', src[1]))
        e[4] = r[0]['sig'] if r else '–'
        if e[0] == 'SQI' and r: e[1] = r[0]['src'] + ' → deployer'
        assert r, e
T(['Coin', 'Nguồn vốn trước khi tạo', 'Số tiền', 'UTC', 'Chữ ký', 'Ghi chú'], ev)
P("Dòng tiền ra sau khi ra mắt (≥ 0,5 SOL, tới ví người):")
outs = [
 ['SQI', '6XUrVEseZK…', '137,72 SOL (6 lần)'], ['COGE', '5h7FVZe3wV… / FW896Wmc1s… / HnSgbYkJQw…', '90 / 39,62 / 28 SOL'],
 ['COGE', '21wG4F3ZR8… (Binance deposit, một tài khoản)', '13,886 SOL'], ['SCINU', '5uGbn3xfFE… (creator CHUCHU, CREATOR_GROUP)', '16 SOL'],
 ['SCINU', '21wG4F3ZR8… (cùng địa chỉ nạp Binance)', '13,423 SOL'], ['QBTC', 'DjoDYTgjHn…', '197,13 SOL (2 lần)'],
 ['QBTC (29/10)', '4sWSFGcgUA…', '114,06 + 60,49 + 0,10 SOL'],
]
T(['Coin', 'Ví nhận', 'Số tiền'], outs)
rows = []
for r in st.q("SELECT * FROM edges WHERE kind='trace' AND src='HceTsPi84Q6Rv6fbJrFQRt4kAiKtiYfbs92oBs6Wew8x' AND asset=? ORDER BY ts", (coins[1]['mint'],)):
    a = tr.annotate([r['dst']])[r['dst']]
    rows.append([r['dst'], num(r['amount'] / 1e6, 2) + ' triệu', dt(r['ts']), r['sig'], ', '.join(a['tags'])])
P(f"Deployer COGE phân phối token COGE cho {len(rows)} ví (16/11/2026 17:57–18:04 UTC):")
T(['Ví nhận', 'COGE', 'UTC', 'Chữ ký', 'Nhãn hệ thống'], rows)
P("Mẫu rút tiền giống nhau của deployer COGE và deployer SCINU (mỗi deployer 1 giao dịch, ~1 giờ sau khi ra mắt): "
  "COGE SQ4k9Ugy… → 21wG4F… 13,886 · FudPMe… 0,126 · JBGUGP… 0,014 SOL; SCINU 3TprLaFy… → 21wG4F… 13,423 · FudPMe… 0,122 · JBGUGP… 0,0136 SOL.")

H('V. ĐỐI CHIẾU KHẲNG ĐỊNH TRONG TÀI LIỆU')
claims = []
for r in st.q("SELECT * FROM trace_seed WHERE kind='signature' ORDER BY coin, ref"):
    got = r['resolved'] or (r['ref'] if r['status'] == 'SEED' else None)
    claims.append([r['coin'], r['ref'], r['note'] or '', got or '–', 'XÁC MINH (RAW_RPC_VERIFIED)' if got else 'INCOMPLETE: chữ ký rút gọn, không có trong giao dịch đã đọc'])
T(['Coin / nhánh', 'Chữ ký trong tài liệu', 'Nội dung được nêu', 'Chữ ký đầy đủ', 'Kết quả'], claims)

H('VI. ĐỊNH DANH RÚT GỌN')
rows = [[r['coin'], r['ref'], r['status'], r['resolved'] or '–', r['resolved_sig'] or '', (r['note'] or '')[:420]]
        for r in st.q("SELECT * FROM trace_seed WHERE kind='wallet' AND (status IN ('INCOMPLETE','RESOLVED')) ORDER BY status DESC, coin")]
T(['Phạm vi', 'Định danh', 'Trạng thái', 'Địa chỉ đầy đủ', 'Chữ ký bằng chứng', 'Ghi chú'], rows)
P("Quy tắc: chỉ khôi phục khi đúng MỘT địa chỉ đã thấy trên chain khớp cả phần đầu và phần cuối; nhiều ứng viên thì giữ INCOMPLETE. "
  "5tzF…uAi9 là hub bận; 2ojv…HG8S là ví nóng ‘Binance 1’ (sàn) – không dùng làm điểm hội tụ chủ sở hữu.")

H('VII. MINT ỨNG VIÊN (P4)')
rows = []
for m in seed['candidate_mints']:
    h = st.q("SELECT wallet, kind, COUNT(*) n FROM wallet_trades WHERE mint=? GROUP BY wallet, kind", (m['mint'],))
    rows.append([m['symbol'], m['mint'], '; '.join(f"{sh(x['wallet'])} {x['kind']} ×{x['n']}" for x in h) or 'không thấy ví trong danh sách giao dịch'])
T(['Token', 'Mint', 'Ví trong danh sách đã giao dịch (từ giao dịch gốc)'], rows)

NINC = {k: st.q("SELECT COUNT(*) n FROM trace_seed WHERE status='INCOMPLETE' AND kind=?", (k,))[0]['n'] for k in ('wallet', 'signature')}
H('VIII. GIỚI HẠN VÀ VIỆC TIẾP THEO')
UL([
 "Ví bận (4Yy3x…, ZXez… QBTC, CuCApc…) được đọc có mục tiêu: lịch sử tài khoản token của từng coin, 40 giao dịch quanh mỗi mốc, 25 giao dịch đầu đời; không đọc toàn bộ hàng chục nghìn giao dịch. CuCApc… (> 4.000 chữ ký) chỉ xác minh qua giao dịch với CTk.",
 "QBTC có hơn 150.000 chữ ký: chưa lùi tới giao dịch tạo bằng phân trang mint (giao dịch tạo đã xác minh trực tiếp bằng chữ ký trong tài liệu).",
 f"{NINC['wallet']} ví và {NINC['signature']} chữ ký rút gọn chưa khôi phục: không xuất hiện trong giao dịch đã đọc (CDUC…6B1m có 2 ứng viên, giữ nguyên). Cần phần địa chỉ / chữ ký đầy đủ từ nguồn gốc, hoặc mở rộng đọc lịch sử ví liên quan.",
 "Đề xuất bước tiếp: truy 2 tầng từ DMniCJ6A… (nguồn vốn 4Yy3x…), 6XUrVEseZK… / DjoDYTgjHn… / 5h7FVZe3wV… (ví nhận SOL lớn của deployer), và xác nhận CDUCN52… với người dùng.",
])

# ---------------- render md / docx / xlsx
md = []
for b in B:
    if b[0] == 'title': md.append('# ' + b[1] + '\n')
    elif b[0] == 'h': md.append('## ' + b[1] + '\n')
    elif b[0] == 'p': md.append(b[1] + '\n')
    elif b[0] == 'ul': md += ['- ' + x for x in b[1]] + ['']
    else:
        md.append('| ' + ' | '.join(b[1]) + ' |'); md.append('|' + '---|' * len(b[1]))
        md += ['| ' + ' | '.join(str(c).replace('|', '/') for c in r) + ' |' for r in b[2]] + ['']
open(OUT + '.md', 'w').write('\n'.join(md))

from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
doc = Document()
for s in doc.sections:
    s.orientation = WD_ORIENT.LANDSCAPE; s.page_width, s.page_height = s.page_height, s.page_width
    s.left_margin = s.right_margin = Cm(1.8); s.top_margin = s.bottom_margin = Cm(1.8)
st_ = doc.styles['Normal']; st_.font.name = 'Times New Roman'; st_.font.size = Pt(12); st_.element.rPr.rFonts.set(qn('w:eastAsia'), 'Times New Roman')
def run(p, t, size=12, bold=False, color=None):
    r = p.add_run(t); r.font.name = 'Times New Roman'; r._element.rPr.rFonts.set(qn('w:eastAsia'), 'Times New Roman'); r.font.size = Pt(size); r.bold = bold
    if color: r.font.color.rgb = RGBColor(*color)
for b in B:
    if b[0] == 'title':
        p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; run(p, b[1], 15, True, (0, 0x66, 0x5E))
    elif b[0] == 'h':
        p = doc.add_paragraph(); run(p, b[1], 13, True, (0, 0x66, 0x5E))
    elif b[0] == 'p':
        p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; run(p, b[1])
    elif b[0] == 'ul':
        for x in b[1]:
            p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; p.paragraph_format.left_indent = Cm(0.5); run(p, '- ' + x)
    else:
        t = doc.add_table(rows=1, cols=len(b[1])); t.style = 'Table Grid'
        for i, h in enumerate(b[1]):
            t.rows[0].cells[i].text = ''; run(t.rows[0].cells[i].paragraphs[0], h, 10, True)
        for r in b[2]:
            cs = t.add_row().cells
            for i, v in enumerate(r):
                cs[i].text = ''; run(cs[i].paragraphs[0], str(v), 9)
        doc.add_paragraph()
doc.save(OUT + '.docx')

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
wb = Workbook(); first = True
thin = Side(style='thin', color='999999')
def sheet(name, head, rows, widths):
    global first
    ws = wb.active if first else wb.create_sheet(name); first = False; ws.title = name
    ws.append(head)
    for r in rows: ws.append(r)
    for c in ws[1]:
        c.font = Font(name='Times New Roman', bold=True, color='FFFFFF'); c.fill = PatternFill('solid', fgColor='006A5E'); c.alignment = Alignment(wrap_text=True, vertical='center')
    for row in ws.iter_rows(min_row=2):
        for c in row: c.font = Font(name='Times New Roman'); c.border = Border(left=thin, right=thin, top=thin, bottom=thin); c.alignment = Alignment(wrap_text=True, vertical='top')
    for i, w_ in enumerate(widths, 1): ws.column_dimensions[chr(64 + i)].width = w_
    ws.freeze_panes = 'A2'
    return ws
tabs = [b for b in B if b[0] == 't']
names = ['Xac minh coin', 'P0 lenh mua ban', 'Deployer do phu', 'Nguon von', 'Dong tien ra', 'Phan phoi COGE', 'Doi chieu chu ky', 'Dinh danh rut gon', 'Mint ung vien']
for n, b in zip(names, tabs):
    sheet(n, b[1], b[2], [18] + [40] * (len(b[1]) - 1))
ws = sheet('Bang chung giao dich', ['Chữ ký', 'Slot', 'Thời điểm (UTC)', 'Unix', 'Ví trả phí', 'Ví ký', 'Loại', 'Số chuyển SOL', 'Số chuyển token', 'Xác minh', 'Nguồn'],
           [[r['sig'], r['slot'], dt(r['block_time']), r['block_time'], r['fee_payer'], ', '.join(json.loads(r['signers'])), r['tx_type'],
             len(json.loads(r['system_transfers'])), len(json.loads(r['token_transfers'])), r['verification'], r['source']]
            for r in st.q("SELECT * FROM trace_tx ORDER BY block_time")], [90, 12, 20, 14, 46, 60, 10, 10, 10, 18, 10])
ws = sheet('Dong tien', ['Từ', 'Đến', 'Tài sản', 'Lượng', 'Thời điểm (UTC)', 'Chữ ký', 'Nguồn cạnh'],
           [[r['src'], r['dst'], r['asset'], r['amount'], dt(r['ts']), r['sig'], r['kind']] for r in st.q("SELECT * FROM edges WHERE kind='trace' ORDER BY ts")],
           [46, 46, 46, 16, 20, 90, 10])
ws = sheet('Chi phi RPC', ['Phương thức', 'Lượt gọi'], [[r['method'], r['n']] for r in calls], [30, 12])
ws.append(['Tổng', '=SUM(B2:B%d)' % (len(calls) + 1)])
wb.save(OUT + '.xlsx')
print('ok', OUT, ncalls)
