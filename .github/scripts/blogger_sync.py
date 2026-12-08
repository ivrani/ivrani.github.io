#!/usr/bin/env python3
"""نشر مقالات «أوراق عبرية» على مدونة Blogger.

ينشر كل مقال حان موعده في الموقع ولم يُنشر بعدُ على Blogger (المقارنة بالعنوان)،
مع الصورة الرئيسية وتعليقها وصندوق «الأصل» ورابط المقال على الموقع.

متغيرات البيئة المطلوبة:
  BLOGGER_BLOG_ID, BLOGGER_CLIENT_ID, BLOGGER_CLIENT_SECRET, BLOGGER_REFRESH_TOKEN
اختيارية:
  BLOGGER_SINCE  تاريخ (YYYY-MM-DD) لا يُنشر ما قبله، لتفادي نقل الأرشيف القديم.
  DRY_RUN=1      يطبع ما سيُنشر دون نشر.
  BLOGGER_REFRESH=1  يعيد كتابة محتوى المقالات المنشورة سابقاً بالبنية الحالية.
  BLOGGER_RESLUG=1   يعيد نشر المقالات ذات الروابط غير المقروءة برابط إنجليزي من اسم ملفها.
"""
import datetime as dt
import glob
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

import markdown
import yaml

API = "https://www.googleapis.com/blogger/v3"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def load_config():
    with open(os.path.join(ROOT, "_config.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def read_post(path):
    raw = open(path, encoding="utf-8").read()
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", raw, re.S)
    if not m:
        return None
    meta = yaml.safe_load(m.group(1)) or {}
    meta["_body"] = m.group(2)
    meta["_path"] = path
    d = meta.get("date")
    if isinstance(d, str):
        d = dt.datetime.strptime(d, "%Y-%m-%d %H:%M:%S %z")
    elif isinstance(d, dt.date) and not isinstance(d, dt.datetime):
        d = dt.datetime.combine(d, dt.time(), dt.timezone(dt.timedelta(hours=3)))
    elif d is None:
        y, mo, da = map(int, os.path.basename(path)[:10].split("-"))
        d = dt.datetime(y, mo, da, tzinfo=dt.timezone(dt.timedelta(hours=3)))
    meta["_date"] = d
    return meta


def post_url(cfg, meta):
    """يطابق permalink: /:year/:month/:day/:title/"""
    d = meta["_date"].astimezone(dt.timezone(dt.timedelta(hours=3)))
    slug = os.path.basename(meta["_path"])[11:-3]
    return f"{cfg['url'].rstrip('/')}/{d:%Y/%m/%d}/{urllib.parse.quote(slug)}/"


def absolute(cfg, url):
    if url and url.startswith("/"):
        return cfg["url"].rstrip("/") + url
    return url


def e(s):
    return html.escape(str(s or ""), quote=True)


def render(cfg, meta):
    """بنية مطابقة لصفحة المقالة في الموقع، يكسوها قالب blogger/theme.xml."""
    parts = []
    if meta.get("subtitle"):
        parts.append(f'<p class="subtitle">{e(meta["subtitle"])}</p>')
    if meta.get("people"):
        parts.append(f'<p class="people">{e(meta["people"])}</p>')
    # مقتطف قصير للرئيسية والبطاقات، ثم فاصل «تتمّة» (يُخفى المقتطف في صفحة المقالة)
    words = re.sub(r"[#>*_`\[\]]|\(http[^)]*\)", "", meta["_body"]).split()
    parts.append(f'<p class="excerpt">{e(" ".join(words[:40]))}…</p>')
    parts.append("<!--more-->")
    if meta.get("image"):
        style = ""
        if meta.get("image_fit"):
            style = f' style="object-fit:{e(meta["image_fit"])};object-position:{e(meta.get("image_position") or "center")}"'
        elif meta.get("image_position"):
            style = f' style="object-position:{e(meta["image_position"])}"'
        cap = e(meta.get("image_caption"))
        if meta.get("image_credit"):
            credit = e(meta["image_credit"])
            if meta.get("image_page"):
                credit = f'<a href="{e(meta["image_page"])}" target="_blank" rel="noopener">{credit}</a>'
            lic = f'، رخصة {e(meta["image_license"])}' if meta.get("image_license") else ""
            cap += f' <span class="credit">(تصوير: {credit}{lic})</span>'
        parts.append(
            f'<figure class="sura"><img src="{e(absolute(cfg, meta["image"]))}"{style} '
            f'alt="{e(meta.get("image_alt"))}" /><figcaption>{cap}</figcaption></figure>'
        )
    parts.append('<div class="matn">\n' + markdown.markdown(meta["_body"], extensions=["extra"]) + '\n</div>')
    if meta.get("source_title"):
        st = e(meta["source_title"])
        if meta.get("source_url"):
            st = f'<a href="{e(meta["source_url"])}" target="_blank" rel="noopener">{st}</a>'
        s = f"نُقلت هذه المقالة بتصرّف عن: {st}"
        if meta.get("source_author"):
            s += f'، بقلم {e(meta["source_author"])}'
        if meta.get("source_site"):
            s += f'، منشورة في {e(meta["source_site"])}'
        if meta.get("source_lang"):
            s += f' ({e(meta["source_lang"])})'
        parts.append(f'<aside class="asl"><h2>الأصل</h2><p>{s}.</p></aside>')
    if os.path.basename(os.path.dirname(os.path.abspath(meta["_path"]))) == "_posts":  # المقالات القديمة لها نسخة في الموقع
        link = post_url(cfg, meta)
        parts.append(f'<p class="nushirat">نُشرت أولاً في <a href="{link}">{e(cfg.get("title"))}</a>.</p>')
    return "\n".join(parts)


class RateLimited(Exception):
    pass


def request(method, url, token=None, data=None, form=False):
    headers = {}
    body = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as err:
        if err.code == 429:
            raise RateLimited()
        sys.exit(f"خطأ {err.code} من {url.split('?')[0]}: {err.read().decode(errors='replace')[:800]}")


def access_token():
    r = request("POST", "https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["BLOGGER_CLIENT_ID"],
        "client_secret": os.environ["BLOGGER_CLIENT_SECRET"],
        "refresh_token": os.environ["BLOGGER_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    }, form=True)
    return r["access_token"]


def existing_posts(token, blog):
    """قائمة المقالات الموجودة على Blogger: المعرّف والعنوان والرابط."""
    items, page = [], None
    while True:
        q = {"fetchBodies": "false", "maxResults": "500", "status": ["live", "scheduled", "draft"]}
        if page:
            q["pageToken"] = page
        r = request("GET", f"{API}/blogs/{blog}/posts?" + urllib.parse.urlencode(q, doseq=True), token)
        for p in r.get("items", []):
            items.append({"id": p["id"], "title": html.unescape(p["title"]).strip(),
                          "slug": os.path.basename(urllib.parse.urlparse(p.get("url", "")).path)[:-5]})
        page = r.get("nextPageToken")
        if not page:
            return items


def slug_of(meta):
    return os.path.basename(meta["_path"])[11:-3]


def main():
    cfg = load_config()
    now = dt.datetime.now(dt.timezone.utc)
    since = os.environ.get("BLOGGER_SINCE", "").strip()
    since_d = dt.date.fromisoformat(since) if since else None
    # _posts: أرشيف الموقع القديم؛ _blogger: المقالات الجديدة (لا يبنيها Jekyll، تُنشر في Blogger وحده)
    files = glob.glob(os.path.join(ROOT, "_posts", "*.md")) + glob.glob(os.path.join(ROOT, "_blogger", "*.md"))
    posts = [p for p in map(read_post, files) if p]
    due = sorted((p for p in posts if p["_date"] <= now and p.get("published", True) is not False
                  and (not since_d or p["_date"].date() >= since_d)), key=lambda p: p["_date"])
    dry = os.environ.get("DRY_RUN") == "1"
    blog = os.environ.get("BLOGGER_BLOG_ID", "")
    token = None if dry else access_token()
    items = [] if dry else existing_posts(token, blog)
    by_slug = {i["slug"]: i for i in items}
    by_title = {i["title"]: i for i in items}
    refresh = os.environ.get("BLOGGER_REFRESH") == "1"
    reslug = os.environ.get("BLOGGER_RESLUG") == "1"
    delay = int(os.environ.get("BLOGGER_DELAY", "20"))
    count = 0
    for p in due:
        title, slug = str(p["title"]).strip(), slug_of(p)
        found = by_slug.get(slug) or by_title.get(title)
        old_url = found and found["slug"] != slug
        if found and found["title"] == title and not (refresh or (reslug and old_url)):
            continue
        content = render(cfg, p)
        labels = [str(p["bab"])] if p.get("bab") else []
        if dry:
            print("سيُنشر:", slug, title)
            continue
        if count:
            time.sleep(delay)
        try:
            if found and not (reslug and old_url):
                r = request("PATCH", f"{API}/blogs/{blog}/posts/{found['id']}", token,
                            {"title": title, "content": content, "labels": labels})
            else:
                if found:  # رابط قديم غير مقروء: يُحذف ويُعاد نشره برابط إنجليزي
                    request("DELETE", f"{API}/blogs/{blog}/posts/{found['id']}", token)
                # Blogger يبني الرابط من العنوان عند النشر الأول، فننشر بعنوان لاتيني ثم نعيده عربياً
                r = request("POST", f"{API}/blogs/{blog}/posts/?isDraft=false", token, {
                    "kind": "blogger#post", "title": slug.replace("-", " "), "content": content,
                    "labels": labels, "published": p["_date"].isoformat()})
                r = request("PATCH", f"{API}/blogs/{blog}/posts/{r['id']}", token, {"title": title})
        except RateLimited:
            print("بلغنا حدّ Blogger المؤقت؛ يُستكمل الباقي في التشغيل القادم.")
            break
        print("نُشر:", title, "→", r.get("url"))
        count += 1
    print(f"تم. نُشر أو حُدّث {count} مقال(ات) على Blogger.")


if __name__ == "__main__":
    main()
