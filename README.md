# rednote-spider

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

小红书关键词爬虫（仅供个人学习研究）。按关键词搜索网页版小红书，抓取笔记的
**标题、正文、话题标签、发布时间、IP 属地、作者信息、互动数据（赞/藏/评/转）、
全部图片、全部评论（含子评论）**，图片自动下载到本地，其余数据保存为 JSON。

## 原理

使用 Playwright 驱动真实 Chromium 访问网页版小红书：

- 登录态持久化在本地浏览器 profile（`.browser/rednote`），首次运行扫码登录一次即可
- 通过拦截页面自身的 XHR 响应获取搜索结果与评论数据（搜索/评论接口自动兼容多版本）
- 笔记详情从页面 SSR 注入的 `__INITIAL_STATE__` 提取，并使用当次搜索返回的
  `xsec_token` 访问详情页
- 全程随机延时 + 真实 UA，去自动化特征；遇到验证码会暂停等待人工处理后继续

## 安装

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
cp .env.example .env   # 按需修改配置
```

## 使用

```bash
.venv/bin/python xhs_spider.py "关键词" --max-notes 20
.venv/bin/python xhs_spider.py "citywalk" --max-notes 50 --headless
```

| 参数 | 说明 |
| --- | --- |
| `keyword` | 搜索关键词（必填） |
| `--max-notes N` | 最多抓取笔记数，默认 20 |
| `--headless` | 无头模式运行浏览器 |
| `--data-dir DIR` | 数据输出目录，默认 `data` |

## 输出结构

```
data/
├── raw/<关键词>/<时间戳>/notes.json   # 笔记 + 评论数据
└── images/<关键词>/<笔记ID>/01.webp   # 图片文件
```

`notes.json` 每条笔记包含：

```jsonc
{
  "note_id": "...",
  "title": "...",
  "desc": "...",
  "tags": ["..."],
  "publish_time": "2025-01-01 12:00:00",
  "ip_location": "...",
  "author": {"nickname": "...", "user_id": "..."},
  "interactions": {"liked": 0, "collected": 0, "comments": 0, "share": 0},
  "image_urls": ["..."],
  "image_files": ["data/images/..."],
  "comments": [
    {
      "user": "...", "content": "...", "time": "...",
      "like_count": 0, "ip_location": "...",
      "sub_comments": [{"user": "...", "content": "..."}]
    }
  ]
}
```

## 配置（.env）

见 `.env.example`：浏览器 profile 目录、headless、slow_mo、导航超时、数据目录。

## 合规声明

本项目仅供学习研究与个人数据备份用途。请控制抓取频率，遵守目标网站服务条款
与相关法律法规，勿将抓取数据用于商业用途或二次分发。使用本项目产生的一切
后果由使用者自行承担。

## 许可证

本项目采用 [MIT + NO CLAUDE License (`MITNC-1.0`)](LICENSE) 协议发布，详情见 [LICENSE](LICENSE) 与 [the-shop/mitnc](https://github.com/the-shop/mitnc)。
