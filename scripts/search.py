#!/usr/bin/env python3
"""黄裕生对话 · 语料检索

按「新增四篇 > 六本著作 > 知网收录文章」的类别权重，叠加发表时间新近度与
关键词命中度排序，返回可回溯到章节与行号的原文段落。

常用：
  python3 scripts/search.py "自由 断裂"
  python3 scripts/search.py "自由" --category new
  python3 scripts/search.py --work a82 --headings
  python3 scripts/search.py --work a82 --lines 50:58
  python3 scripts/search.py "本相" --card
  python3 scripts/search.py --list-q70
  python3 scripts/search.py --direct 76
"""
import argparse
import json
import math
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REFS = HERE.parent / "references"
INDEX = json.loads((REFS / "corpus-index.json").read_text(encoding="utf-8"))
RECORDS = {r["code"]: r for r in INDEX["records"]}
ZIPS = {
    "corpus-main.zip": zipfile.ZipFile(REFS / "corpus-main.zip"),
    "corpus-new-four.zip": zipfile.ZipFile(REFS / "corpus-new-four.zip"),
}
CACHE = {}
CAT_LABEL = {"new": "新增四篇", "book": "著作", "article": "文章"}


def text_of(code):
    if code not in CACHE:
        r = RECORDS[code]
        CACHE[code] = ZIPS[r["pack"]].read(r["member"]).decode("utf-8-sig")
    return CACHE[code]


def passages(md):
    section, buf, start = "正文", [], 0
    lines = md.splitlines()
    for i, line in enumerate(lines, 1):
        if re.match(r"^\s{0,3}#{1,6}\s+", line):
            if buf:
                yield section, start, i - 1, "\n".join(buf)
                buf = []
            section = clean(re.sub(r"^\s{0,3}#{1,6}\s+", "", line))
        elif not line.strip():
            if buf:
                yield section, start, i - 1, "\n".join(buf)
                buf = []
        elif re.match(r"^\[\^[^\]]+\]:", line.strip()):
            # 脚注定义（原刊出处、参考文献）不是正文，不参与检索与引用
            if buf:
                yield section, start, i - 1, "\n".join(buf)
                buf = []
        else:
            if not buf:
                start = i
            buf.append(line)
    if buf:
        yield section, start, len(lines), "\n".join(buf)


def clean(s):
    """去掉 HTML 标记、Markdown 脚注引用（[^fn1]、[^znc4] 等）与多余空白。"""
    s = re.sub(r"<sup>.*?</sup>", "", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"\[\^[^\]]+\]", "", s)
    return re.sub(r"[ \t]+", " ", s).strip()


def year_of(rec):
    m = re.search(r"(?:19|20)\d{2}", str(rec["year"]))
    return int(m.group(0)) if m else 1997


def recency(rec):
    return max(0.0, min(1.0, (year_of(rec) - 1997) / 29.0))


def pick(args):
    rows = list(RECORDS.values())
    if args.work:
        rows = [r for r in rows if r["code"] == args.work]
    if args.category:
        rows = [r for r in rows if r["category"] == args.category]
    if args.year_from:
        rows = [r for r in rows if year_of(r) >= args.year_from]
    if args.year_to:
        rows = [r for r in rows if year_of(r) <= args.year_to]
    return rows


def search(args):
    terms = [t.casefold() for t in re.split(r"[\s,，、]+", args.keywords.strip()) if t]
    if not terms:
        return []
    cand = []
    for rec in pick(args):
        title_c = (rec["title"] + " " + " ".join(rec.get("headings") or [])).casefold()
        for section, a, b, p in passages(text_of(rec["code"])):
            low = p.casefold()
            hits = [t for t in terms if t in low]
            if not hits:
                continue
            ctx = sum(1 for t in terms if t in title_c or t in section.casefold())
            freq = sum(low.count(t) for t in hits)
            score = (len(hits) * 2.0 + ctx * 1.5 + rec["weight"] * 2.0
                     + recency(rec) * 0.8 + min(freq, 8) * 0.12
                     + (1.5 if len(hits) == len(terms) else 0.0))
            if args.prefer_new and rec["category"] == "new":
                score += 4.0
            cand.append({
                "code": rec["code"], "title": rec["title"],
                "category": rec["category"], "category_label": CAT_LABEL[rec["category"]],
                "weight": rec["weight"], "year": rec["year"],
                "time_label": rec["time_label"], "section": section,
                "first_line": a, "last_line": b, "quote": clean(p),
                "matched": hits, "score": round(score, 3),
                "library_code": rec.get("library_code"),
                "location": (f"{section or '正文'} · 第 {a} 行" if a == b
                             else f"{section or '正文'} · 第 {a}–{b} 行"),
            })
    cand.sort(key=lambda x: (-x["score"], -int(x["code"][1:])))
    out, per = [], {}
    for c in cand:
        if per.get(c["code"], 0) >= 2:
            continue
        out.append(c)
        per[c["code"]] = per.get(c["code"], 0) + 1
        if len(out) >= args.limit:
            break
    return out


def show_q70_list():
    rows = []
    for p in sorted((REFS / "q70").glob("*.md")):
        for m in re.finditer(r"^##\s*(\d+)\.\s*(.+)$", p.read_text(encoding="utf-8"), re.M):
            rows.append((int(m.group(1)), m.group(2).strip()))
    for n, t in sorted(rows):
        print(f"{n:>3}. {t}")
    print(f"\n共 {len(rows)} 题。")


def direct(n):
    for p in sorted((REFS / "q70").glob("*.md")):
        txt = p.read_text(encoding="utf-8")
        m = re.search(rf"^##\s*{n}\.\s*.+?$(.*?)(?=^##\s|\Z)", txt, re.M | re.S)
        if m:
            print(m.group(1).strip())
            return
    print(f"未找到第 {n} 题。", file=sys.stderr)
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("keywords", nargs="*", help="检索词，空格分隔，多词为并集加权")
    ap.add_argument("--work", help="限定作品编号，如 a82、b06、a97")
    ap.add_argument("--category", choices=["new", "book", "article"])
    ap.add_argument("--year-from", type=int, dest="year_from")
    ap.add_argument("--year-to", type=int, dest="year_to")
    ap.add_argument("--limit", type=int, default=6)
    ap.add_argument("--prefer-new", action="store_true", dest="prefer_new",
                    help="强制新增四篇置顶")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--card", action="store_true", help="输出与问答台 sources 对齐的引文卡")
    ap.add_argument("--headings", action="store_true", help="列出指定作品的章节")
    ap.add_argument("--lines", help="读取行区间，如 50:58")
    ap.add_argument("--show", action="store_true", help="输出指定作品全文")
    ap.add_argument("--list-q70", action="store_true", dest="list_q70")
    ap.add_argument("--direct", type=int, help="输出第 N 题的既有答案")
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args()

    if args.stats:
        for c in ("new", "book", "article"):
            rows = [r for r in RECORDS.values() if r["category"] == c]
            print(f"{CAT_LABEL[c]}: {len(rows)} 项, {sum(r['chars'] for r in rows):,} 字")
        print(f"合计: {len(RECORDS)} 项, {sum(r['chars'] for r in RECORDS.values()):,} 字")
        return
    if args.list_q70:
        show_q70_list()
        return
    if args.direct:
        direct(args.direct)
        return
    if args.work and args.headings:
        rec = RECORDS.get(args.work)
        if not rec:
            sys.exit(f"未找到作品 {args.work}")
        print(f"{rec['code']}《{rec['title']}》 {rec['time_label']}")
        for h in rec.get("headings") or ["（无章节目次）"]:
            print(" ", h)
        return
    if args.work and args.show:
        print(text_of(args.work))
        return
    if args.work and args.lines:
        a, b = (int(x) for x in args.lines.split(":"))
        for i, line in enumerate(text_of(args.work).splitlines(), 1):
            if a <= i <= b:
                print(f"{i:>5}  {line}")
        return

    args.keywords = " ".join(args.keywords)
    if not args.keywords.strip():
        ap.print_help()
        return
    hits = search(args)

    if args.json or args.card:
        payload = []
        for h in hits:
            if args.card:
                payload.append({
                    "work": h["code"], "title": h["title"],
                    "location": h["location"].replace("第 ", "Markdown 第 "),
                    "quote": h["quote"].strip(),
                    "note": f"{h['category_label']} · {h['time_label']}",
                })
            else:
                payload.append(h)
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return

    if not hits:
        print("未命中。换关键词、分概念再查，或放宽 --year-from / --category。")
        return
    for i, h in enumerate(hits, 1):
        lib = f"｜文库 {h['library_code']}" if h["library_code"] else ""
        print(f"[{i}] {h['code']}《{h['title']}》")
        print(f"    {h['category_label']} · {h['time_label']} · 权重 {h['weight']}｜{h['location']}{lib}")
        print(f"    命中：{'、'.join(h['matched'])}｜得分 {h['score']}")
        q = h["quote"].strip()
        print("    " + (q if len(q) <= 420 else q[:420] + "…"))
        print()


if __name__ == "__main__":
    main()
