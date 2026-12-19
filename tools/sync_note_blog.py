#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MIRAiseブログ × note RSS 自動同期スクリプト

note の RSS (https://note.com/brisk_zinnia5459/rss) を取得し、
blog.html の「記事一覧グリッド」と「新着記事」セクションへ
未掲載の note 記事を自動で追加する。

設計方針:
- 既存カードの HTML はそのまま保持する（カテゴリ・有料マーク・PV・表示タイトルを失わない）。
- RSS からは新規記事の追加だけを行う。既存記事の削除・上書きはしない。
- 新規記事のカテゴリはタイトルキーワードから自動付与し、判定できない場合は
  misc（その他）に倒す（後から blog.html の data-cat を直せばよい）。
- 有料/無料は RSS から判別できないため、タイトルに「有料」を含む場合のみ有料扱いとし、
  それ以外は無料扱いで追加して summary の "paid_unverified" に新規タイトルを列挙する
  （呼び出し側が目視確認するための合図）。
- 「人気記事」セクションは note の閲覧数ベースの手動キュレーションなので触らない。
- 記事ごとの表示上書き（ARTICLE_OVERRIDES）: 特定記事のサムネイル写真とテーマ表示は
  カテゴリ判定（data-cat）と切り離して記事IDで固定でき、再同期でも上書きされない。
  上書き登録が無い新規記事はカテゴリ別SVGアイコンで追加されるが、その場合は
  summary の "photo_unregistered" にタイトルを列挙し、写真・テーマ未登録である
  ことを呼び出し側へ明示する（無言で汎用アイコンのまま流さない）。
- blog.html 内の note 記事リンクには計測用パラメータ ?ref=blog-list を付ける。
  既存カードとの照合ではクエリ文字列を除いて同一判定する（付けたまま照合すると
  既存記事を新規と誤認して二重追加してしまうため）。
- blog.html を更新したときは、あわせて sitemap.xml の blog.html エントリの
  <lastmod> を当日（Asia/Tokyo）へ更新する（sitemap.xml が無い・該当エントリが
  無い場合は何もしない）。呼び出し側（cron）は blog.html と sitemap.xml を
  セットで push すること。

使い方:
  python3 sync_note_blog.py [--source-dir DIR] [--rss-file FILE] [--dry-run]

終了コード: 0=成功（変更なし含む）, 2=RSS取得/解析エラー, 3=blog.html構造エラー
標準出力に JSON サマリを出す。
"""

import argparse
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime
from email.utils import parsedate_to_datetime

RSS_URL = "https://note.com/brisk_zinnia5459/rss"
NOTE_HOSTS = ("note.com/brisk_zinnia5459/n/",)
SITE_BASE = "https://miraise-jp.github.io/miraise-site/"
BLOG_PAGE_URL = SITE_BASE + "blog.html"

# カテゴリ定義: id -> (表示名, サムネイルクラス)
CATS = {
    "fortnite-ping": ("フォートナイト｜Ping・回線", "th-ping"),
    "fortnite-fps": ("フォートナイト｜FPS・設定", "th-fps"),
    "pc": ("PC・トラブル解決", "th-pc"),
    "network": ("回線・ネットワーク", "th-network"),
    "gadget": ("ガジェット・機材", "th-gadget"),
    "behavior": ("行動分析", "th-behavior"),
    "ai": ("AI・サービス", "th-ai"),
    "misc": ("その他", "th-misc"),
}
CAT_ORDER = ["fortnite-ping", "fortnite-fps", "pc", "network", "gadget", "behavior", "ai", "misc"]

# カテゴリごとの SVG アイコン（既存カードと同一パス、size は呼び出し側で差し替え）
ICONS = {
    "fortnite-ping": '<polyline points="2 12 7 12 10 5 14 19 17 12 22 12"/>',
    "fortnite-fps": '<path d="M12 15a7 7 0 1 1 7-7"/><polyline points="12 12 16 8"/><circle cx="12" cy="12" r="1.6"/>',
    "pc": '<rect x="2" y="4" width="20" height="13" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
    "network": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18z"/>',
    "gadget": '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0"/><line x1="12" y1="19" x2="12" y2="22"/>',
    "behavior": '<line x1="4" y1="20" x2="20" y2="20"/><rect x="5" y="11" width="3.4" height="9"/><rect x="10.3" y="7" width="3.4" height="13"/><rect x="15.6" y="13" width="3.4" height="7"/>',
    "ai": '<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8z"/>',
    "misc": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/>',
}


def svg_icon(cat, size):
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
        f'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true">{ICONS[cat]}</svg>'
    )


# 記事ごとの表示上書き（note記事ID -> 表示設定）
# カテゴリ（data-cat）は自動判定のまま変えず、サムネイル写真とテーマ表示だけを
# 記事単位で固定する。グリッドへの新規追加（render_grid_card）と新着ミニカード
# （render_mini）の両方で参照され、再同期でカテゴリ別SVGへ戻ることを防ぐ。
# 2026-12-19 新設: 「ゲーム環境の配線整理」はトップ（写真＋テーマ「ゲーム」）と
# 一覧グリッド（ガジェットのSVG）で表示が割れたため、トップ側に合わせて固定する。
ARTICLE_OVERRIDES = {
    "nff86a1988bec": {  # ゲーム環境の配線整理｜コントローラー周りをすっきりさせる収納のコツ（2026-12-18公開）
        "photo": "assets/media-photo-daily-01.webp",  # トップページと同じ写真
        "group": "ゲーム",
        "image": "controller",
        "theme_label": "ゲーム",
    },
    # 2026-12-19 公開の6件。写真はトップページ（index.html）のカードと同じものを
    # 記事IDで固定する（一覧グリッド・新着ミニでも同じ写真になる）。
    # テーマ（data-group）はブログ側の絞り込み語彙に合わせる: ガジェット系は
    # 画面JSのカテゴリ既定（gadget -> スマホ PC 音声）を明示化し、misc 2件は
    # 暮らしに寄せる。表示ラベルは記事の主題どおり「ガジェット」「暮らし」。
    "nb486478755c4": {  # クリスマスセールのガジェット10選。まずは充電まわりと定番から（Day1）
        "photo": "assets/media-photo-daily-04.webp",
        "group": "スマホ PC 音声",
        "image": "laptop-desk",
        "theme_label": "ガジェット",
    },
    "nb0ff17f016a7": {  # 自分へのご褒美に。クリスマスセールのガジェット10選（Day2）
        "photo": "assets/media-photo-daily-03.webp",
        "group": "スマホ PC 音声",
        "image": "headphones",
        "theme_label": "ガジェット",
    },
    "ne1e3cf7b49b7": {  # プレゼントに選びたい、クリスマスセールのガジェット10選（Day3）
        "photo": "assets/media-photo-daily-02.webp",
        "group": "スマホ PC 音声",
        "image": "headphones",
        "theme_label": "ガジェット",
    },
    "n6ecb41ad5f4f": {  # セール終了前に。駆け込みで見る実用ガジェット10選（Day4）
        "photo": "assets/media-photo-daily-01.webp",
        "group": "スマホ PC 音声",
        "image": "laptop-desk",
        "theme_label": "ガジェット",
    },
    "n87936d8ead81": {  # セールの『昨日→今日』を並べようとして、Amazonの規約で手が止まった話
        "photo": "assets/media-photo-daily-01.webp",
        "group": "暮らし",
        "image": "laptop-desk",
        "theme_label": "暮らし",
    },
    "n09dda313c98c": {  # 電子レンジの「突沸」は本当に危ない。仕組みと防ぎ方
        "photo": "assets/media-photo-daily-01.webp",
        "group": "暮らし",
        "image": "laptop-desk",
        "theme_label": "暮らし",
    },
}


def note_id_of(url):
    """note記事URLから記事ID（n + 英数字）を取り出す。取れなければ空文字。"""
    m = re.search(r"/n/(n[0-9a-z]+)", url or "")
    return m.group(1) if m else ""


def apply_override(rec):
    """ARTICLE_OVERRIDES に登録された記事の写真・テーマ表示を固定値で上書きする。"""
    ov = ARTICLE_OVERRIDES.get(note_id_of(rec.get("url", "")))
    if ov:
        rec["photo"] = ov["photo"]
        rec["group"] = ov["group"]
        rec["image_key"] = ov["image"]
        rec["theme_label"] = ov["theme_label"]
    return rec


def guess_category(title):
    """タイトルからカテゴリを推定する。判定できない場合は 'misc'。"""
    t = title
    if any(k in t for k in ("行動分析", "損得で読む", "人間の行動", "行動はどこまで予測")):
        return "behavior"
    if "GPU使用率" in t:
        return "fortnite-fps"
    fortnite = ("フォートナイト" in t) or ("Fortnite" in t) or ("fortnite" in t)
    if fortnite and any(k in t for k in ("カスタムマッチ", "FPS", "カクつ", "GPU", "フレームレート", "PAD", "OBS", "録画", "入力遅延")):
        return "fortnite-fps"
    if fortnite and any(k in t for k in ("Ping", "パケットロス", "ラグ", "LANケーブル", "ジッター")):
        return "fortnite-ping"
    if fortnite and any(k in t for k in ("熱", "温度", "設定")):
        return "fortnite-fps"
    if fortnite and "回線" in t:
        return "fortnite-ping"
    if any(k in t for k in ("光回線", "VPN", "Wi-Fi", "ギガ", "ネットワーク", "プロバイダ")):
        return "network"
    if any(k in t for k in ("マイク", "スマホ", "キーボード", "マウス", "コントローラー", "イヤホン", "ヘッドホン", "ガジェット")):
        return "gadget"
    if any(k in t for k in ("Claude", "ChatGPT", "Gemini", "Muse", "AI", "エージェント")):
        return "ai"
    if any(k in t for k in ("PC", "Chrome", "Windows", "powercfg", "スリープ", "CPU", "グリス", "ブラウザ", "パソコン")):
        return "pc"
    return "misc"


def fetch_rss(url):
    req = urllib.request.Request(url, headers={"User-Agent": "miraise-blog-sync/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def parse_rss(data):
    root = ET.fromstring(data)
    items = []
    tagset = set()
    for item in root.iter("item"):
        rec = {}
        for child in item:
            tagset.add(child.tag)
        rec["title"] = (item.findtext("title") or "").strip()
        rec["link"] = (item.findtext("link") or "").strip()
        pub = item.findtext("pubDate")
        dt = parsedate_to_datetime(pub) if pub else None
        rec["pub"] = dt
        rec["date"] = dt.strftime("%Y-%m-%d") if dt else ""
        thumb = item.find("{http://search.yahoo.com/mrss/}thumbnail")
        rec["thumbnail"] = thumb.get("url") if thumb is not None else None
        items.append(rec)
    return items, sorted(tagset)


CARD_RE = re.compile(r'<a class="vcard article-item"[^>]*>.*?</a>', re.DOTALL)
ATTR_RE = lambda name: re.compile(r'data-' + name + r'="([^"]*)"')


def parse_grid(page):
    """グリッド内の既存カードを {url: record} と出現順リストで返す。"""
    m = re.search(r'<div class="vgrid" id="grid">(.*?)<p id="empty"', page, re.DOTALL)
    if not m:
        raise ValueError("grid region not found")
    region = m.group(1)
    records = {}
    order = []
    for cm in CARD_RE.finditer(region):
        raw = cm.group(0)
        href_m = re.search(r'href="([^"]*)"', raw)
        url = href_m.group(1) if href_m else ""
        # ?ref=blog-list 等の計測パラメータは記事URLの同一判定に含めない
        url = url.split("?")[0]
        def attr(name, default=""):
            am = ATTR_RE(name).search(raw)
            return am.group(1) if am else default
        svg_m = re.search(r'(<svg.*?</svg>)', raw, re.DOTALL)
        th_m = re.search(r'<span class="thumb (th-[a-z]+)">', raw)
        img_m = re.search(r'<img class="mr-topic-image" src="([^"]*)"', raw)
        label_m = re.search(r'<span class="mr-topic-name">([^<]*)</span>', raw)
        rec = {
            "url": url,
            "cat": attr("cat"),
            "title": html.unescape(attr("title")),
            "date": attr("date"),
            "pv": attr("pv", "0"),
            "paid": attr("paid") == "1",
            "raw": raw,
            "svg": svg_m.group(1) if svg_m else "",
            "th": th_m.group(1) if th_m else "",
            "photo": img_m.group(1) if img_m else "",
            "group": attr("group"),
            "image_key": attr("image"),
            "theme_label": html.unescape(label_m.group(1)) if label_m else "",
            "is_note": any(h in url for h in NOTE_HOSTS),
            "pub": None,
        }
        apply_override(rec)
        records[url] = rec
        order.append(url)
    return records, order


def render_grid_card(rec):
    cat = rec["cat"]
    catname, th = CATS[cat]
    title_attr = html.escape(rec["title"], quote=True)
    title_text = html.escape(rec["title"], quote=False)
    paid_attr = ' data-paid="1"' if rec["paid"] else ""
    badge = '<span class="paid-badge">有料</span>' if rec["paid"] else ""
    href = rec["url"]
    if any(h in href for h in NOTE_HOSTS) and "?" not in href:
        href = href + "?ref=blog-list"
    group_attr = ""
    if rec.get("group"):
        group_attr = f' data-group="{html.escape(rec["group"], quote=True)}"'
    image_attr = ""
    if rec.get("image_key"):
        image_attr = f' data-image="{html.escape(rec["image_key"], quote=True)}"'
    if rec.get("photo"):
        # 写真カード（既存の写真カードと同じ並び: img -> テーマラベル -> 有料バッジ）
        label = html.escape(rec.get("theme_label", ""), quote=False)
        thumb_inner = (
            f'<img class="mr-topic-image" src="{rec["photo"]}" alt="" width="640" height="300" loading="lazy">'
            f'<span class="mr-topic-name">{label}</span>{badge}'
        )
    else:
        thumb_inner = f'{svg_icon(cat, 52)}{badge}'
    return (
        f'<a class="vcard article-item" data-cat="{cat}"{group_attr}{image_attr} data-title="{title_attr}" '
        f'data-date="{rec["date"]}" data-pv="0"{paid_attr} href="{href}" target="_blank" rel="noopener">\n'
        f'          <span class="thumb {th}">{thumb_inner}</span>\n'
        f'          <span class="vbody"><span class="vtitle">{title_text}</span>'
        f'<span class="vmeta">{catname} ・ {rec["date"]}</span></span>\n'
        f'        </a>'
    )


def render_mini(rec):
    catname = CATS[rec["cat"]][0]
    title_text = html.escape(rec["title"], quote=False)
    paid_suffix = " ・ 有料" if rec["paid"] else ""
    href = rec["url"]
    if any(h in href for h in NOTE_HOSTS) and "?" not in href:
        href = href + "?ref=blog-list"
    if note_id_of(rec["url"]) in ARTICLE_OVERRIDES and rec.get("photo"):
        # 表示上書き対象の記事は、新着ミニカードでも写真＋テーマ表示を維持する
        label = html.escape(rec.get("theme_label", ""), quote=False)
        thumb_inner = (
            f'<img class="mr-topic-image" src="{rec["photo"]}" alt="" width="640" height="300" loading="lazy">'
            f'<span class="mr-topic-name">{label}</span>'
        )
    else:
        thumb_inner = rec["svg"].replace('width="52"', 'width="44"').replace('height="52"', 'height="44"')
    return (
        f'<a class="vcard mini" href="{href}" target="_blank" rel="noopener">\n'
        f'          <span class="thumb {rec["th"]}">{thumb_inner}</span>\n'
        f'          <span class="vbody"><span class="vtitle">{title_text}</span>'
        f'<span class="vmeta">{catname} ・ {rec["date"]}{paid_suffix}</span></span>\n'
        f'        </a>'
    )


def rebuild_grid(page, records, order, new_urls):
    """カテゴリ順にグループ化してグリッドを再構築する。新規は各グループ先頭。"""
    groups = {c: [] for c in CAT_ORDER}
    others = []
    for url in order:
        rec = records[url]
        if rec["cat"] in groups:
            groups[rec["cat"]].append(rec)
        else:
            others.append(rec)
    for c in CAT_ORDER:
        news = [r for r in groups[c] if r["url"] in new_urls]
        olds = [r for r in groups[c] if r["url"] not in new_urls]
        groups[c] = news + olds
    parts = []
    for c in CAT_ORDER:
        if not groups[c]:
            continue
        parts.append(f'\n        <!-- {CATS[c][0]} -->')
        for rec in groups[c]:
            parts.append('\n        ' + rec["raw"])
    for rec in others:
        parts.append('\n        ' + rec["raw"])
    new_inner = ''.join(parts) + '\n      '
    new_page, n = re.subn(
        r'(<div class="vgrid" id="grid">).*?(</div>\s*<p id="empty")',
        lambda mo: mo.group(1) + new_inner + mo.group(2),
        page, count=1, flags=re.DOTALL,
    )
    if n != 1:
        raise ValueError("grid rebuild failed")
    return new_page


def rebuild_latest(page, records):
    """新着セクションを note 記事の公開日時上位5件で再構築する。"""
    note_recs = [r for r in records.values() if r["is_note"] and r["pub"] is not None]
    note_recs.sort(key=lambda r: r["pub"], reverse=True)
    top5 = note_recs[:5]
    inner = ''.join('\n        ' + render_mini(r) for r in top5) + '\n      '
    new_page, n = re.subn(
        r'(<section class="block" id="latest-sec">\s*<h2>新着記事</h2>\s*<div class="hscroll">).*?(\n\s*</div>\s*</section>)',
        lambda mo: mo.group(1) + inner + mo.group(2),
        page, count=1, flags=re.DOTALL,
    )
    if n != 1:
        raise ValueError("latest rebuild failed")
    return new_page


def today_jst():
    """Asia/Tokyo の当日を YYYY-MM-DD で返す（zoneinfo が無ければローカル日付）。"""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()
    except Exception:
        return date.today().isoformat()


def update_sitemap_lastmod(source_dir, page_url, date_str):
    """sitemap.xml の page_url エントリの <lastmod> を date_str へ更新する。

    sitemap.xml が無い・該当エントリが無い場合は何もせず False を返す。
    実際にファイル内容が変わった場合のみ True を返す。
    """
    path = os.path.join(source_dir.rstrip("/"), "sitemap.xml")
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8") as f:
        xml = f.read()
    pat = re.compile(
        r"(<url>\s*<loc>" + re.escape(page_url) + r"</loc>)(\s*<lastmod>)([^<]*)(</lastmod>)",
    )
    new_xml, n = pat.subn(lambda mo: mo.group(1) + mo.group(2) + date_str + mo.group(4), xml)
    if n == 0:
        # <lastmod> が無いエントリには </loc> の直後へ挿入する
        pat2 = re.compile(r"(<url>\s*<loc>" + re.escape(page_url) + r"</loc>)")
        new_xml, n = pat2.subn(lambda mo: mo.group(1) + f"\n    <lastmod>{date_str}</lastmod>", xml)
        if n == 0:
            return False
    if new_xml == xml:
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_xml)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-dir", default="/home/hatch/workspace/miraise-site")
    ap.add_argument("--rss-file", default=None, help="テスト用: ローカルの RSS XML を使う")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    blog_path = args.source_dir.rstrip("/") + "/blog.html"
    page = open(blog_path, encoding="utf-8").read()

    try:
        data = open(args.rss_file, "rb").read() if args.rss_file else fetch_rss(RSS_URL)
        rss_items, rss_tags = parse_rss(data)
    except Exception as e:
        print(json.dumps({"error": f"rss: {e}"}, ensure_ascii=False))
        return 2

    try:
        records, order = parse_grid(page)
    except Exception as e:
        print(json.dumps({"error": f"parse: {e}"}, ensure_ascii=False))
        return 3

    # RSS の公開日時を既存レコードへ紐付け（新着並び替え用）
    for it in rss_items:
        if it["link"] in records:
            records[it["link"]]["pub"] = it["pub"]

    added = []
    paid_unverified = []
    photo_unregistered = []
    new_urls = set()
    for it in rss_items:
        url = it["link"]
        if not url or url in records:
            continue
        cat = guess_category(it["title"])
        # 有料記事の正本リスト（2026-12-09 総点検で確定。タイトル判定だけでは漏れるため ID でも判定する）
        PAID_IDS = {
            "na8cdbe018b1d", "n345410d0a249", "n15841813c3a3", "ncead823e99d9",
            "n7236d3502bb1",  # No.10 行動分析・第1回（部分有料・2026-12-09確認）
        }
        paid = ("有料" in it["title"]) or any(pid in url for pid in PAID_IDS)
        rec = {
            "url": url,
            "cat": cat,
            "title": it["title"],
            "date": it["date"],
            "pv": "0",
            "paid": paid,
            "svg": svg_icon(cat, 52),
            "th": CATS[cat][1],
            "photo": "",
            "group": "",
            "image_key": "",
            "theme_label": "",
            "is_note": True,
            "pub": it["pub"],
        }
        apply_override(rec)
        rec["raw"] = render_grid_card(rec)
        records[url] = rec
        order.append(url)
        new_urls.add(url)
        added.append({"title": it["title"], "url": url, "cat": cat, "date": it["date"], "paid": paid})
        if not paid:
            paid_unverified.append(it["title"])
        if not rec["photo"]:
            # 写真・テーマの上書き登録が無い記事はSVGアイコンで追加される。
            # 無言で流さず、未登録であることを summary へ記録する。
            photo_unregistered.append(it["title"])

    changed = False
    new_page = page
    if added:
        try:
            new_page = rebuild_grid(new_page, records, order, new_urls)
            new_page = rebuild_latest(new_page, records)
        except Exception as e:
            print(json.dumps({"error": f"rebuild: {e}"}, ensure_ascii=False))
            return 3
        changed = new_page != page

    sitemap_updated = False
    if changed and not args.dry_run:
        with open(blog_path, "w", encoding="utf-8") as f:
            f.write(new_page)
        try:
            sitemap_updated = update_sitemap_lastmod(args.source_dir, BLOG_PAGE_URL, today_jst())
        except Exception:
            sitemap_updated = False

    print(json.dumps({
        "added": added,
        "paid_unverified": paid_unverified,
        "photo_unregistered": photo_unregistered,
        "changed": changed,
        "sitemap_lastmod_updated": sitemap_updated,
        "dry_run": args.dry_run,
        "note_articles_total": sum(1 for r in records.values() if r["is_note"]),
        "rss_items": len(rss_items),
        "rss_item_tags": rss_tags,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
