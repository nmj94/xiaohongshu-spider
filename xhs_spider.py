#!/usr/bin/env python3
"""小红书关键词爬虫。

按关键词搜索网页版小红书，抓取笔记的标题、正文、全部图片（下载到本地）
和评论（含子评论），结果保存为 JSON。

用法:
    .venv/bin/python xhs_spider.py "穿搭" --max-notes 10
    .venv/bin/python xhs_spider.py "露营" --headless

首次运行会打开浏览器窗口，请用小红书 App 扫码登录；
登录态保存在 .browser/rednote，之后无需重复登录。

配置读取自 .env（见 .env.example）:
    CRAWLER_USER_DATA_DIR / CRAWLER_HEADLESS / CRAWLER_SLOW_MO_MS
    CRAWLER_NAV_TIMEOUT_MS / APP_DATA_DIR

仅限个人学习研究使用，请控制抓取频率并遵守目标网站服务条款。
"""

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

API_SEARCH = re.compile(r"/api/sns/web/v\d+/search/notes")
API_FEED = re.compile(r"/api/sns/web/v\d+/feed(?!\w)")
API_COMMENTS = re.compile(r"/api/sns/web/v\d+/comment/page")
API_SUB_COMMENTS = re.compile(r"/api/sns/web/v\d+/comment/sub")


def load_env():
    env = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip()
    defaults = {
        "CRAWLER_USER_DATA_DIR": ".browser/rednote",
        "CRAWLER_HEADLESS": "false",
        "CRAWLER_SLOW_MO_MS": "50",
        "CRAWLER_NAV_TIMEOUT_MS": "45000",
        "APP_DATA_DIR": "data",
    }
    for key, value in defaults.items():
        env.setdefault(key, value)
    return env


def parse_count(value):
    if value is None:
        return None
    text = str(value).strip()
    match = re.match(r"^([\d.]+)(万|亿)?$", text)
    if not match:
        return text
    number = float(match.group(1))
    if match.group(2) == "万":
        number *= 10000
    elif match.group(2) == "亿":
        number *= 100000000
    return int(number)


def ts_to_str(value):
    if not value:
        return ""
    try:
        number = int(value)
        if number > 1e12:
            number //= 1000
        return datetime.fromtimestamp(number).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value)


def safe_name(text, limit=60):
    name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", text).strip("_")
    return (name or "notes")[:limit]


def extract_image_url(image):
    url = image.get("url")
    if url:
        return url
    for info in reversed(image.get("info_list") or []):
        if info.get("url"):
            return info["url"]
    return None


class XhsSpider:
    def __init__(self, context, page, keyword, max_notes):
        self.context = context
        self.page = page
        self.keyword = keyword
        self.max_notes = max_notes

        self.search_items = []
        self._seen_note_ids = set()
        self.note_detail = {}
        self.root_comments = {}
        self.extra_sub_comments = {}
        self.current_note = None

        self.page.on("response", self._on_response)

    def _on_response(self, response):
        try:
            url = response.url
            if API_SEARCH.search(url):
                data = response.json().get("data") or {}
                for item in data.get("items") or []:
                    if item.get("model_type") != "note":
                        continue
                    note_id = item.get("id")
                    if not note_id or note_id in self._seen_note_ids:
                        continue
                    self._seen_note_ids.add(note_id)
                    card = item.get("note_card") or {}
                    interact = card.get("interact_info") or {}
                    self.search_items.append(
                        {
                            "note_id": note_id,
                            "xsec_token": item.get("xsec_token") or "",
                            "title": card.get("display_title") or "",
                            "type": card.get("type") or "",
                            "user": (card.get("user") or {}).get("nickname") or "",
                            "liked_count": interact.get("liked_count"),
                        }
                    )
            elif API_FEED.search(url) and self.current_note:
                data = response.json().get("data") or {}
                items = data.get("items") or []
                if items:
                    self.note_detail[self.current_note] = items[0].get("note_card") or {}
            elif API_COMMENTS.search(url) and self.current_note:
                data = response.json().get("data") or {}
                comments = data.get("comments") or []
                if comments:
                    self.root_comments.setdefault(self.current_note, []).extend(comments)
            elif API_SUB_COMMENTS.search(url) and self.current_note:
                root_id = (parse_qs(urlparse(url).query).get("root_comment_id") or [""])[0]
                data = response.json().get("data") or {}
                comments = data.get("comments") or []
                if root_id and comments:
                    self.extra_sub_comments.setdefault((self.current_note, root_id), []).extend(comments)
        except Exception:
            pass

    def _is_logged_in(self):
        try:
            return self.page.evaluate(
                """() => !!document.querySelector('.user a[href^="/user/profile/"]')
                        || !!document.querySelector('.side-bar-component img')"""
            )
        except Exception:
            return False

    def ensure_login(self):
        self.page.goto("https://www.xiaohongshu.com", wait_until="domcontentloaded")
        self.page.wait_for_timeout(2500)
        if self._is_logged_in():
            print("[ok] 已有登录态")
            return
        print("[!!] 请在打开的浏览器窗口中用小红书 App 扫码登录...")
        deadline = time.time() + 180
        while time.time() < deadline:
            self.page.wait_for_timeout(2000)
            if self._is_logged_in():
                print("[ok] 登录成功，登录态已持久化")
                return
        raise SystemExit("登录超时，请重试")

    def search(self):
        url = (
            "https://www.xiaohongshu.com/search_result?keyword=%s&source=web_explore_feed"
            % quote(self.keyword)
        )
        print('[search] "%s" ...' % self.keyword)
        self.page.goto(url, wait_until="domcontentloaded")
        deadline = time.time() + 20
        while not self.search_items and time.time() < deadline:
            self.page.wait_for_timeout(1000)
        if not self.search_items:
            raise SystemExit("搜索无结果或被拦截（可能需要先在浏览器里完成验证/登录）")

        stall = 0
        while len(self.search_items) < self.max_notes:
            before = len(self.search_items)
            if not self._click_next_page():
                self._scroll_page(self.page)
            self.page.wait_for_timeout(random.randint(1800, 3000))
            if len(self.search_items) == before:
                stall += 1
                if stall >= 4:
                    break
            else:
                stall = 0
        print("[search] 共获取 %d 条笔记" % len(self.search_items))

    def _click_next_page(self):
        for selector in ("button.next", ".pagination .next", ".btn-next"):
            locator = self.page.locator(selector)
            if locator.count() and locator.first.is_visible():
                try:
                    locator.first.click(timeout=2000)
                    return True
                except Exception:
                    continue
        try:
            locator = self.page.get_by_text("下一页", exact=True).first
            if locator.count() and locator.is_visible():
                locator.click(timeout=2000)
                return True
        except Exception:
            pass
        return False

    def _scroll_page(self, page):
        page.evaluate(
            """() => {
                const selectors = ['.note-scroller', '.comments-container', '.interaction-container'];
                for (const selector of selectors) {
                    const el = document.querySelector(selector);
                    if (el && el.scrollHeight > el.clientHeight) {
                        el.scrollTop = el.scrollHeight;
                        return;
                    }
                }
                window.scrollTo(0, document.body.scrollHeight);
            }"""
        )

    def _expand_replies(self):
        return self.page.evaluate(
            """() => {
                const els = Array.from(document.querySelectorAll('a, div, span, button'))
                    .filter(el => !el.children.length && /^展开/.test((el.textContent || '').trim()));
                els.forEach(el => el.click());
                return els.length;
            }"""
        )

    def _extract_note_state(self, note_id):
        try:
            return self.page.evaluate(
                """(noteId) => {
                    const map = ((window.__INITIAL_STATE__ || {}).note || {}).noteDetailMap || {};
                    const n = (map[noteId] || {}).note;
                    if (!n) return null;
                    const pickImage = (img) => {
                        let url = img.url || '';
                        if (!url && (img.infoList || []).length) {
                            url = img.infoList[img.infoList.length - 1].url || '';
                        }
                        return {url: url, width: img.width, height: img.height};
                    };
                    const user = n.user ? (n.user.userInfo || n.user) : {};
                    const interact = n.interactInfo || {};
                    return {
                        title: n.title || '',
                        desc: n.desc || '',
                        type: n.type || '',
                        time: n.time,
                        ip_location: n.ipLocation || '',
                        user: {
                            nickname: user.nickname || user.nickName || '',
                            user_id: user.userId || user.user_id || '',
                        },
                        interact_info: {
                            liked_count: interact.likedCount,
                            collected_count: interact.collectedCount,
                            comment_count: interact.commentCount,
                            share_count: interact.shareCount,
                        },
                        tag_list: (n.tagList || []).map(
                            (t) => (typeof t === 'string' ? {name: t} : {name: t.name || t.tagName || ''})
                        ),
                        image_list: (n.imageList || []).map(pickImage).filter((i) => i.url),
                    };
                }""",
                note_id,
            )
        except Exception:
            return None

    def crawl_note(self, item):
        note_id = item["note_id"]
        self.current_note = note_id
        self.root_comments[note_id] = []

        url = "https://www.xiaohongshu.com/explore/%s?xsec_token=%s&xsec_source=pc_search" % (
            note_id,
            quote(item["xsec_token"]),
        )
        print("[note] %s %s" % (note_id, item["title"][:30]))
        self.page.goto(url, wait_until="domcontentloaded")

        deadline = time.time() + 20
        while time.time() < deadline and note_id not in self.note_detail:
            card = self._extract_note_state(note_id)
            if card:
                self.note_detail[note_id] = card
                break
            self.page.wait_for_timeout(600)
        if note_id not in self.note_detail:
            print("      [warn] 未捕获到详情数据，可能遇到验证，尝试人工处理后继续")
            self._manual_wait("如浏览器中有验证码/异常，请处理后按回车继续（直接回车跳过）")

        self._load_all_comments(note_id)
        self.page.wait_for_timeout(random.randint(800, 1600))

    def _load_all_comments(self, note_id):
        def collected():
            roots = self.root_comments.get(note_id) or []
            return len(roots) + sum(
                len(v) for (nid, _), v in self.extra_sub_comments.items() if nid == note_id
            )

        stall = 0
        for _ in range(80):
            before = collected()
            self._expand_replies()
            self._scroll_page(self.page)
            self.page.wait_for_timeout(random.randint(900, 1600))
            if collected() == before:
                stall += 1
                if stall >= 4:
                    break
            else:
                stall = 0

    def _manual_wait(self, message):
        try:
            input("      %s " % message)
        except EOFError:
            self.page.wait_for_timeout(5000)

    def download_images(self, note_id, urls, image_dir):
        folder = image_dir / safe_name(self.keyword) / note_id
        folder.mkdir(parents=True, exist_ok=True)
        files = []
        for index, url in enumerate(urls, 1):
            if url.startswith("//"):
                url = "https:" + url
            path = None
            for _ in range(3):
                try:
                    resp = self.context.request.get(
                        url, headers={"Referer": "https://www.xiaohongshu.com/"}
                    )
                    if resp.ok:
                        content_type = resp.headers.get("content-type") or ""
                        ext = "webp" if "webp" in content_type else "jpg"
                        path = folder / ("%02d.%s" % (index, ext))
                        path.write_bytes(resp.body())
                        break
                except Exception:
                    pass
                time.sleep(1.0)
            if path:
                files.append(str(path.relative_to(ROOT)))
            time.sleep(random.uniform(0.2, 0.6))
        return files

    def build_note(self, item, image_files, crawl_time):
        note_id = item["note_id"]
        card = self.note_detail.get(note_id) or {}
        interact = card.get("interact_info") or {}
        user = card.get("user") or {}

        image_urls = []
        for image in card.get("image_list") or []:
            url = extract_image_url(image)
            if url:
                image_urls.append(url)

        comments = []
        seen_ids = set()

        def map_comment(comment):
            info = comment.get("user_info") or {}
            return {
                "comment_id": comment.get("id"),
                "user": info.get("nickname"),
                "user_id": info.get("user_id"),
                "content": comment.get("content"),
                "time": ts_to_str(comment.get("create_time")),
                "like_count": comment.get("like_count"),
                "ip_location": comment.get("ip_location"),
            }

        for root in self.root_comments.get(note_id) or []:
            root_id = root.get("id")
            if root_id in seen_ids:
                continue
            seen_ids.add(root_id)
            subs = list(root.get("sub_comments") or [])
            subs.extend(self.extra_sub_comments.get((note_id, root_id)) or [])
            sub_list, seen_sub = [], set()
            for sub in subs:
                if sub.get("id") in seen_sub:
                    continue
                seen_sub.add(sub.get("id"))
                sub_list.append(map_comment(sub))
            entry = map_comment(root)
            entry["sub_comment_count"] = parse_count(root.get("sub_comment_count"))
            entry["sub_comments"] = sub_list
            comments.append(entry)

        return {
            "keyword": self.keyword,
            "note_id": note_id,
            "url": "https://www.xiaohongshu.com/explore/%s" % note_id,
            "type": card.get("type") or item.get("type"),
            "title": card.get("title") or item.get("title") or "",
            "desc": card.get("desc") or "",
            "tags": [tag.get("name") for tag in card.get("tag_list") or [] if tag.get("name")],
            "publish_time": ts_to_str(card.get("time")),
            "ip_location": card.get("ip_location"),
            "author": {
                "nickname": user.get("nickname") or item.get("user"),
                "user_id": user.get("user_id"),
            },
            "interactions": {
                "liked": parse_count(interact.get("liked_count")),
                "collected": parse_count(interact.get("collected_count")),
                "comments": parse_count(interact.get("comment_count")),
                "share": parse_count(interact.get("share_count")),
            },
            "image_urls": image_urls,
            "image_files": image_files,
            "comment_count_collected": len(comments),
            "comments": comments,
            "crawl_time": crawl_time,
        }


def main():
    parser = argparse.ArgumentParser(
        description="小红书关键词爬虫：抓取笔记标题/正文/图片/评论",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='示例: .venv/bin/python xhs_spider.py "citywalk" --max-notes 10',
    )
    parser.add_argument("keyword", help="搜索关键词")
    parser.add_argument("--max-notes", type=int, default=20, help="最多抓取笔记数（默认 20）")
    parser.add_argument("--headless", action="store_true", help="无头模式（覆盖 .env）")
    parser.add_argument("--data-dir", default=None, help="数据输出目录（覆盖 .env 的 APP_DATA_DIR）")
    args = parser.parse_args()

    env = load_env()
    data_dir = ROOT / (args.data_dir or env["APP_DATA_DIR"])
    image_dir = data_dir / "images"
    run_dir = data_dir / "raw" / safe_name(args.keyword) / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)

    user_data_dir = ROOT / env["CRAWLER_USER_DATA_DIR"]
    user_data_dir.mkdir(parents=True, exist_ok=True)
    headless = args.headless or env["CRAWLER_HEADLESS"].lower() == "true"

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(user_data_dir),
            headless=headless,
            slow_mo=int(env["CRAWLER_SLOW_MO_MS"]),
            user_agent=UA,
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        context.set_default_timeout(int(env["CRAWLER_NAV_TIMEOUT_MS"]))
        page = context.pages[0] if context.pages else context.new_page()

        spider = XhsSpider(context, page, args.keyword, args.max_notes)
        try:
            spider.ensure_login()
            spider.search()

            notes = []
            crawl_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for item in spider.search_items[: args.max_notes]:
                spider.crawl_note(item)
                card = spider.note_detail.get(item["note_id"]) or {}
                image_urls = [u for u in (extract_image_url(img) for img in card.get("image_list") or []) if u]
                image_files = []
                if image_urls:
                    image_files = spider.download_images(item["note_id"], image_urls, image_dir)
                notes.append(spider.build_note(item, image_files, crawl_time))
                print(
                    "      -> 图片 %d 张, 评论 %d 条"
                    % (len(image_files), notes[-1]["comment_count_collected"])
                )
                time.sleep(random.uniform(2.0, 4.0))

            out_file = run_dir / "notes.json"
            out_file.write_text(
                json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            total_images = sum(len(n["image_files"]) for n in notes)
            total_comments = sum(n["comment_count_collected"] for n in notes)
            print(
                "\n[done] 笔记 %d 篇 | 图片 %d 张 | 评论 %d 条\n      数据: %s\n      图片: %s"
                % (len(notes), total_images, total_comments, out_file, image_dir / safe_name(args.keyword))
            )
        finally:
            context.close()


if __name__ == "__main__":
    main()
