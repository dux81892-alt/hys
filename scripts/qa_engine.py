#!/usr/bin/env python3
"""黄裕生对话 · 回答引擎

把 search.py 的检索能力包装成 V15/V16 问答页可直接消费的回答卡：

  第 0 层  direct     命中 87 题既有答案，原样给出，只把行内出处变成可点引文
  第 1 层  general    未命中直答，但既有论述里有高度相关的段落 → 跨作品综合解读
  第 2 层  retrieval  都没有，退回原文检索 → 证据卡（只给原文与出处，不代写判断）

三种模式都不编造引文：citations 全部来自语料原文或既有答案里的行内出处。
"""
import html
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REFS = HERE.parent / "references"
sys.path.insert(0, str(HERE))
import search as corpus  # noqa: E402

INDEX = corpus.INDEX
RECORDS = corpus.RECORDS
CAT_LABEL = {"new": "新增四篇", "book": "著作", "article": "文章"}

# ---------------------------------------------------------------- 目录与别名

def norm_title(s):
    """书名归一：去掉书名号、引号、标点与空白，只留汉字与字母数字。"""
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", s or "")


ALIAS = {}
for _r in RECORDS.values():
    full = norm_title(_r["title"])
    ALIAS.setdefault(full, _r)
    for sep in ("——", "—", "："):
        if sep in _r["title"]:
            ALIAS.setdefault(norm_title(_r["title"].split(sep)[0]), _r)

KIND_NOTE = {
    "new": "新增四篇 · 未刊稿",
    "book": "专著",
    "article": "知网收录文章及其他文稿",
}


def resolve_work(cited_title):
    """把引文里的书名（可能是简称）对回 105 条目录。"""
    return ALIAS.get(norm_title(cited_title))


def canonical(title):
    rec = resolve_work(title)
    if not rec:
        return {"work": None, "title": title if title.startswith("《") else f"《{title}》",
                "kind": "", "note": "其他文稿"}
    return {"work": rec["code"], "title": f"《{rec['title']}》", "kind": rec["kind"],
            "note": f"{rec['kind']} · {rec['time_label']}"}


# ---------------------------------------------------------------- q70 既有答案

Q70 = []
for _p in sorted((REFS / "q70").glob("*.md")):
    _txt = _p.read_text(encoding="utf-8")
    for _m in re.finditer(r"^##\s*(\d+)\.\s*(.+?)\s*$(.*?)(?=^##\s|\Z)", _txt, re.M | re.S):
        Q70.append({"n": int(_m.group(1)), "title": _m.group(2).strip(),
                    "body": _m.group(3).strip()})
Q70.sort(key=lambda x: x["n"])


def q70_paragraphs():
    for item in Q70:
        for para in re.split(r"\n\s*\n", item["body"]):
            para = para.strip()
            if not para or para.startswith("**参考**"):
                continue
            yield item, para


Q70_PARA = list(q70_paragraphs())

# ---------------------------------------------------------------- 引文解析

CITE = re.compile(r"[（(]\s*《([^》]+)》([^（）()]*)[）)]")
SAME = re.compile(r"[（(]\s*(?:同上|同篇|同书)([^（）()]*)[）)]")
QUOTED = re.compile(r"[「“『]([^」”』]{4,300})[」”』]")


def _quote_before(text, pos):
    """取出处前的引号原文；没有引号就退回升引号前的最后一句。"""
    head = text[:pos]
    found = None
    for m in QUOTED.finditer(head):
        if pos - m.end() <= 3:
            found = m.group(1).strip()
    if found:
        return found
    cut = max(head.rfind("。"), head.rfind("；"))
    seg = head[cut + 1:] if cut >= 0 else head
    seg = seg.strip(" 　，、;；")
    return (seg[:120] + "…") if len(seg) > 120 else seg


def extract_citations(text, limit=4):
    """从既有答案的行内出处生成引文卡；同一作品同一位置只留一条。"""
    out, seen, last_title = [], set(), None
    marks = [(m.start(), m, "full") for m in CITE.finditer(text)]
    marks += [(m.start(), m, "same") for m in SAME.finditer(text)]
    for pos, m, kind in sorted(marks, key=lambda x: x[0]):
        if kind == "full":
            title, loc = m.group(1).strip(), m.group(2).strip(" ，,")
            last_title = title
        else:
            if not last_title:
                continue
            title, loc = last_title, m.group(1).strip(" ，,")
        key = (norm_title(title), loc)
        if key in seen:
            continue
        seen.add(key)
        meta = canonical(title)
        out.append({
            "work": meta["work"], "title": meta["title"], "location": loc or "正文",
            "quote": _quote_before(text, pos), "note": meta["note"],
            "span": [m.start(), m.end()],
        })
        if len(out) >= limit:
            break
    return out


def _is_ref_para(text):
    """参考书目段：以 **参考** / 参考： 开头，或整段只有书名罗列。"""
    t = text.strip()
    if not t:
        return True
    if re.match(r"^\*{0,2}参考\*{0,2}\s*[:：]", t):
        return True
    if re.match(r"^参考\s*[:：]", t):
        return True
    return False


def _render_refs(text, cites):
    """把行内（《书名》…L165）替换成角标按钮，返回 HTML 段落。"""
    if not cites:
        return [html.escape(p) for p in re.split(r"\n\s*\n", text)
                if p.strip() and not _is_ref_para(p)]
    spans = sorted([(c["span"][0], c["span"][1], i) for i, c in enumerate(cites)], reverse=True)
    cut = text
    for a, b, i in spans:
        cut = cut[:a] + f"@@REF{i}@@" + cut[b:]
    paras = []
    for block in re.split(r"\n\s*\n", cut):
        block = block.strip()
        if not block or _is_ref_para(block):
            continue
        esc = html.escape(block)
        esc = re.sub(r"@@REF(\d)@@", lambda m: (
            f'<button class="ref" data-source="{m.group(1)}" type="button" '
            f'aria-label="查看引文{int(m.group(1)) + 1}">{int(m.group(1)) + 1}</button>'), esc)
        paras.append(esc)
    return paras


# ---------------------------------------------------------------- 提问解析

STOP = ["请问", "请", "我想问", "想问", "想了解", "介绍一下", "解释一下", "说明一下", "谈谈", "讲讲",
        "黄裕生", "黄老师", "作者", "他", "她", "我", "你", "我们", "你们", "他们",
        "如何理解", "怎样理解", "怎么理解", "什么是", "什么叫", "何谓", "是什么意思", "是什么",
        "有什么关系", "关系是什么", "为什么", "怎么样", "如何", "为什么说", "是否", "能不能",
        "可以", "应该", "综合", "著作", "文章", "引用原文回答", "引用原文", "原文", "回答",
        "有什么区别", "有何区别", "区分", "区别", "不同", "差异", "怎么区分", "怎么看", "看待",
        "请问一下", "一下", "这个", "那个", "这些", "那些", "方面", "问题", "观点", "看法"]

STOP_RE = re.compile("|".join(sorted((re.escape(s) for s in STOP), key=len, reverse=True)))

TERMS = """自由 自由意志 自律 任性 责任 义务 权利 人权 正义 尊严 平等 宽容 差异 承认 承诺 信守
断裂 连续 本相 角色 人格 身份 主体 个体 共同体 社会 国家 主权 权力 制度 法律 契约 民主 民族
伦理 道德 善 底线之善 高标之善 美德 良知 幸福 爱 友爱 普遍之爱 让—存在 第三位格
存在 存在者 本原 本体 本质 实体 实存 真理 理性 知性 感性 直观 范畴 判断 逻辑 纯思 先验
时间 永恒 瞬间 当下 历史 未来 可能性 目的论 必然性 因果 自然 科学 技术 语言 文字 知识
上帝 神 信仰 宗教 启示 灵魂 精神 死亡 命运 生命 意义 虚无 无 有无 超越 绝对
现代性 全球化 世界哲学 多元 普遍性 普遍主义 孔子 仁爱 天人合一 儒家 道家 传统 教育
现象学 形而上学 存在论 第一哲学 康德 海德格尔 胡塞尔 奥古斯丁 托马斯 亚里士多德 柏拉图
笛卡尔 斯宾诺莎 苏格拉底 维特根斯坦 尼采 黑格尔 马克思 人工智能 注意力 算法""".split()

VOCAB = sorted(set(TERMS) | {h for r in RECORDS.values() for h in (r.get("headings") or [])},
               key=len, reverse=True)

BIGRAM_STOP = set("的了是吗呢吧在有和与及或我你他它这那很就都也还又而但不没最更太多少么呀啊哦")


def key_terms(question, limit=4):
    text = STOP_RE.sub(" ", question)
    text = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", " ", text)
    hits = [t for t in VOCAB if t in text and len(t) >= 2]
    hits.sort(key=lambda t: (-len(t), text.find(t)))
    picked, used = [], set()
    for t in hits:
        if any(t in p or p in t for p in picked):
            continue
        picked.append(t)
        used.add(t)
        if len(picked) >= limit:
            break
    if picked:
        return picked
    chunks = [c for c in text.split() if len(c) >= 2]
    grams = []
    for c in chunks:
        for i in range(len(c) - 1):
            g = c[i:i + 2]
            if g[0] in BIGRAM_STOP or g[1] in BIGRAM_STOP:
                continue
            grams.append(g)
    return grams[:limit]


# ---------------------------------------------------------------- 直答匹配

def _core(s):
    s = STOP_RE.sub("", s)
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", "", s)


def _bigrams(s):
    s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]+", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def match_direct(question):
    qn = _core(question)
    if not qn or len(qn) > 40:
        return None
    best, best_score = None, 0.0
    for item in Q70:
        tn = _core(item["title"])
        if not tn:
            continue
        if qn == tn:
            return item
        if len(qn) == 1:
            continue
        ratio = min(len(qn), len(tn)) / max(len(qn), len(tn))
        if ratio >= 0.5 and (tn.endswith(qn) or qn.endswith(tn)):
            score = 0.78
        else:
            a, b = _bigrams(qn), _bigrams(tn)
            score = len(a & b) / len(a | b)
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= 0.72 else None


# ---------------------------------------------------------------- 三层回答

def _sentence(text, limit=58):
    m = re.match(r"(.+?[。！？])", text.replace("\n", " "))
    s = (m.group(1) if m else text).strip()
    return s if len(s) <= limit else s[:limit - 1] + "…"


def _related(cites, extra_codes=(), limit=5):
    out = []
    for c in cites:
        if c["work"] and c["work"] not in out:
            out.append(c["work"])
    for code in extra_codes:
        if code not in out:
            out.append(code)
    return out[:limit]


def _demo_key(question, matched):
    if matched:
        return {"自由": "main", "责任": "follow", "断裂": "rupture"}.get(
            _core(matched["title"]).replace("如何理解", ""))
    return None


def direct_card(item, question):
    cites = extract_citations(item["body"])
    paras = _render_refs(item["body"], cites)
    body = "".join(f"<p>{p}</p>" for p in paras)
    return {
        "mode": "direct", "question": question,
        "lead": _sentence(item["body"]),
        "answer": item["body"],
        "answer_html": body,
        "citations": [{k: c[k] for k in ("work", "title", "location", "quote", "note")} for c in cites],
        "related": _related(cites),
        "demo_key": _demo_key(question, item),
        "followups": [],
        "trace": {"layer": "第 0 层 · 既有答案直答", "matched": f"{item['n']}. {item['title']}",
                  "terms": [], "hits": 0},
    }


def _score_para(para, terms):
    low = para.casefold()
    hits = [t for t in terms if t.casefold() in low]
    return len(hits) * 2 + sum(low.count(t.casefold()) for t in hits) * 0.2, hits


def general_card(question, item, para, terms):
    blocks = [(para, extract_citations(para, limit=3))]
    opening = next((q for q in re.split(r"\n\s*\n", item["body"])
                    if q.strip() and not q.strip().startswith("**参考**")), para)
    best_score, _ = _score_para(para, terms)
    total = len(para)
    for other, opara in Q70_PARA:
        if opara == para or len(blocks) >= 2:
            continue
        if _score_para(opara, terms)[0] < max(4, best_score * 0.8) or total + len(opara) > 1500:
            continue
        blocks.append((opara, extract_citations(opara, limit=2)))
        total += len(opara)
    flat, chunks = [], []
    for block, own in blocks:
        offset = len(flat)
        flat += own
        paras = _render_refs(block, own)
        if offset:
            paras = [re.sub(r'data-source="(\d+)"',
                            lambda m: f'data-source="{int(m.group(1)) + offset}"', p) for p in paras]
        chunks += paras
        if len(flat) >= 4:
            break
    flat = flat[:4]
    chunks = [re.sub(r'data-source="(\d+)"',
                     lambda m: f'data-source="{m.group(1)}"' if int(m.group(1)) < len(flat) else "",
                     p) for p in chunks]
    body = "".join(f"<p>{p}</p>" for p in chunks)
    return {
        "mode": "general", "question": question,
        "lead": _sentence(opening),
        "answer": "\n\n".join(b for b, _ in blocks),
        "answer_html": body,
        "citations": [{k: c[k] for k in ("work", "title", "location", "quote", "note")} for c in flat],
        "related": _related(flat),
        "demo_key": None, "followups": [],
        "trace": {"layer": "第 1 层 · 既有论述综合", "matched": f"{item['n']}. {item['title']}",
                  "terms": terms, "hits": len(blocks)},
    }


def retrieval_card(question, terms):
    class Args:
        work = None
        category = None
        year_from = None
        year_to = None
        prefer_new = False
        limit = 12
    Args.keywords = " ".join(terms)
    hits = corpus.search(Args)
    if not hits:
        return {
            "mode": "empty", "question": question,
            "lead": "现有语料里没有检索到直接相关的段落。",
            "answer": "换一个说法或更具体的概念再问一次，例如把「它为什么重要」改成「自由与责任的关系」。",
            "answer_html": "<p>换一个说法或更具体的概念再问一次，例如把「它为什么重要」改成「自由与责任的关系」。</p>",
            "citations": [], "related": [], "demo_key": None, "followups": [],
            "trace": {"layer": "未命中", "matched": "", "terms": terms, "hits": 0},
        }
    # 只靠一个泛词命中的长问题，视为没有直接讨论
    top = max(hits, key=lambda h: h["score"])
    covered = [t for t in terms if t.casefold() in top["quote"].casefold()]
    if len(terms) >= 3 and len(covered) < 2:
        return {
            "mode": "empty", "question": question,
            "lead": "现有语料没有直接讨论这个问题。",
            "answer": "可以换成黄裕生讨论过的概念再问，例如自由、责任、权利、时间、信仰、断裂。",
            "answer_html": "<p>可以换成黄裕生讨论过的概念再问，例如自由、责任、权利、时间、信仰、断裂。</p>",
            "citations": [], "related": [], "demo_key": None, "followups": [],
            "trace": {"layer": "未命中", "matched": "、".join(terms), "terms": terms, "hits": len(hits)},
        }
    picked, per_work = [], {}
    for h in hits:
        if per_work.get(h["code"], 0) >= 1:
            continue
        per_work[h["code"]] = 1
        picked.append(h)
        if len(picked) >= 3:
            break
    cites, blocks = [], []
    for i, h in enumerate(picked):
        rec = RECORDS[h["code"]]
        title = f"《{rec['title']}》"
        loc = h["location"]
        quote = re.sub(r"\s+", " ", h["quote"]).strip()
        quote = (quote[:320] + "…") if len(quote) > 320 else quote
        cites.append({"work": h["code"], "title": title, "location": loc, "quote": quote,
                      "note": f"{rec['kind']} · {rec['time_label']}"})
        blocks.append(
            f'<h3>{html.escape(h["section"] or "正文")}</h3>'
            f'<blockquote>{html.escape(quote)}'
            f'<button class="ref" data-source="{i}" type="button" aria-label="查看引文{i + 1}">{i + 1}</button>'
            f'</blockquote>'
            f'<p class="muted">{html.escape(title)} · {html.escape(loc)}</p>')
    weak = len(picked) == 1
    lead = (f"检索到 {len(cites)} 处直接相关的原文，先给出段落与出处，判断留给读者核对上下文。"
            if not weak else "现有语料没有直接讨论这个问题，下面几段含有相关概念，可作参照，请自行核对上下文。")
    return {
        "mode": "retrieval", "question": question,
        "lead": lead,
        "answer": "\n\n".join(f"{c['title']}（{c['location']}）：{c['quote']}" for c in cites),
        "answer_html": "".join(blocks),
        "citations": cites,
        "related": _related(cites),
        "demo_key": None,
        "followups": [],
        "trace": {"layer": "第 2 层 · 原文检索", "matched": "、".join(terms),
                  "terms": terms, "hits": len(hits)},
    }


def answer(question, force=None):
    """force: None / 'direct' / 'general' / 'retrieval'，便于后台排查。"""
    question = (question or "").strip()
    if not question:
        raise ValueError("问题为空")
    if force != "retrieval" and force != "general":
        hit = match_direct(question)
        if hit:
            return direct_card(hit, question)
    terms = key_terms(question)
    if not terms:
        return retrieval_card(question, [question[:8]])
    if force != "retrieval":
        scored = []
        for item, para in Q70_PARA:
            sc, hits = _score_para(para, terms)
            if item["title"] and any(t in item["title"] for t in hits):
                sc += 2
            if sc > 0:
                scored.append((sc, len(hits), item, para))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        if scored:
            top = scored[0]
            need = 2 if len(terms) == 1 else max(4, len(terms) * 1.5)
            if top[0] >= need and top[1] >= min(2, len(terms)):
                return general_card(question, top[2], top[3], terms)
    return retrieval_card(question, terms)


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "自由与责任有什么关系"
    print(json.dumps(answer(q), ensure_ascii=False, indent=1))
