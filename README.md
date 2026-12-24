# B 站歌单收藏助手

按歌单或歌名批量搜索 B 站视频，自动把每首歌**收藏量最高**的视频加入指定收藏夹。

支持 **Apple Music** 与 **网易云音乐** 歌单，提供三种使用方式：

| 方式 | 入口 | 说明 |
| --- | --- | --- |
| 命令行 / 桌面脚本 | `bilibili_fav.py`、`启动.bat` | 交互式运行，适合本地批量处理 |
| 本地网页版 | `bilibili_fav_web.py`、`启动网页版.bat`、`web/index.html` | 仅在 `127.0.0.1` 监听的图形界面，实时展示进度 |
| 油猴脚本 | `bilibili-fav.user.js` | 直接在 B 站页面内运行，无需本地 Python 环境 |

## 环境要求

- Windows（其他系统可手动运行 Python 脚本）
- Python 3.10+（已在 Python 3.13 下验证）
- 浏览器：内置 Chromium（由 Playwright 管理）、Edge 或 Chrome
- 首次运行需要在弹出的浏览器窗口中手动登录 B 站；如使用网易云隐私歌单，还需先用 `--netease-login` 扫码登录网易云音乐

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

依赖仅 `playwright`，版本见 `requirements.txt`。

## 使用方法

### 1. 命令行版

双击 `启动.bat`，或：

```powershell
.\.venv\Scripts\python.exe bilibili_fav.py
```

运行时会依次询问歌单链接（或直接输入歌名关键词）、处理范围、每首歌抓取的搜索页数和目标收藏夹。

常用参数：

```powershell
# 指定歌单、只处理前 20 首、收藏到「KTV 必点」
.\.venv\Scripts\python.exe bilibili_fav.py --playlist "<歌单链接>" --limit 20 --folder "KTV 必点"

# 直接指定歌曲关键词，只搜索不收藏
.\.venv\Scripts\python.exe bilibili_fav.py --keywords "周杰伦 晴天" "稻香" --dry-run

# 检查浏览器与 B 站接口连通性
.\.venv\Scripts\python.exe bilibili_fav.py --check-env

# 打开浏览器扫码登录网易云音乐（访问隐私歌单前使用）
.\.venv\Scripts\python.exe bilibili_fav.py --netease-login
```

全部参数：

| 参数 | 说明 |
| --- | --- |
| `--playlist URL` | Apple Music 或网易云音乐歌单链接；不传则交互输入 |
| `--keywords KW ...` | 直接指定搜索关键词列表 |
| `--folder NAME` | 目标收藏夹名称；不传则从列表中选择 |
| `--limit N` | 只处理歌单前 N 首（1-500） |
| `--pages N` | 每首歌曲抓取的搜索页数（1-10） |
| `--concurrency N` | 并行搜索的歌曲数量（1-5） |
| `--search-delay SEC` | 同首歌曲翻页间隔秒数（0.5-30） |
| `--fav-delay SEC` | 收藏操作间隔秒数（0.5-30） |
| `--priority KW ...` | 标题优先词列表，按顺序优先匹配（覆盖配置文件） |
| `--profile-dir DIR` | 浏览器持久化用户目录，默认 `.browser_profile` |
| `--channel NAME` | 浏览器通道：`auto` 会依次尝试内置 Chromium、Edge、Chrome |
| `--auto-create-folder` | `--folder` 指定的收藏夹不存在时自动新建 |
| `--dry-run` | 只搜索并输出结果，不执行收藏 |
| `--check-env` | 检查浏览器与 B 站接口连通性后退出 |
| `--netease-login` | 打开浏览器完成网易云音乐扫码登录后退出 |
| `--config PATH` | 配置文件路径，默认同目录 `config.json` |

结果默认保存到 `results/bilibili_fav_YYYYMMDD_HHMMSS.csv`，包含歌曲、歌手、搜索关键词、处理状态、视频标题、UP 主、收藏量、播放量、aid、BV 号与链接等字段。

### 2. 网页版

双击 `启动网页版.bat`，或：

```powershell
.\.venv\Scripts\python.exe bilibili_fav_web.py
```

启动后会自动打开浏览器访问 `http://127.0.0.1:8765`（可用 `--port` 修改端口，`--no-browser` 禁止自动打开）。网页版与命令行版共用 `config.json` 与 `.browser_profile` 登录态，可在页面中选择歌单/关键词、目标收藏夹、抓取页数，并实时查看处理结果与下载 CSV。

### 3. 油猴脚本

1. 安装 [Tampermonkey](https://www.tampermonkey.net/) 浏览器扩展。
2. 新建脚本并粘贴 `bilibili-fav.user.js` 的内容，或把脚本文件拖入扩展管理页安装。
3. 打开并登录 [bilibili.com](https://www.bilibili.com/)，页面内即可解析 Apple Music / 网易云音乐歌单并批量搜索收藏，无需本地服务。

## 配置说明

`config.json` 为可选配置文件，未提供的项使用默认值：

| 字段 | 说明 | 默认值 |
| --- | --- | --- |
| `pages_per_keyword` | 每首歌抓取的搜索页数 | `2` |
| `concurrency` | 并行搜索歌曲数 | `2` |
| `search_page_delay_seconds` | 搜索翻页间隔（秒） | `2.5` |
| `favorite_delay_seconds` | 收藏操作间隔（秒） | `1.5` |
| `preferred_title_keywords` | 标题优先词（按顺序优先匹配） | 见文件 |
| `auto_create_folder` | 收藏夹不存在时是否自动新建 | `false` |
| `browser_profile_dir` | 浏览器持久化目录 | `.browser_profile` |
| `browser_channel` | 浏览器通道，`auto` / `msedge` / `chrome` / `chromium` | `auto` |
| `default_playlist_url` | 网页版默认歌单链接 | `""` |

## 匹配规则

- 每首歌使用「歌名 + 歌手」作为搜索关键词，取搜索结果中匹配度较高的视频。
- 优先选择标题包含 `preferred_title_keywords` 中词的视频（按列表顺序），其次按收藏量从高到低排序。
- 已在收藏夹内的视频会跳过；同一首歌命中同一视频视为重复而不重复收藏。
- 可通过 `--dry-run` 先预览匹配结果再执行收藏。

## 注意事项

- 本工具通过浏览器自动化调用 B 站网页接口，请合理设置延迟与并发，避免请求过于频繁导致风控或账号受限。
- 登录态保存在 `.browser_profile` 目录中，**不要**把该目录提交或分享给他人。
- 仅用于个人整理音乐收藏，请遵守 B 站与音乐平台的使用条款。

## 免责声明

本项目仅供个人学习、研究与整理个人音乐收藏使用，不提供任何音视频内容，也不代表 B 站、网易云音乐或 Apple Music 的官方立场。

- 本项目通过浏览器自动化访问平台公开页面及网页接口，未获得任何平台官方授权；相关平台的使用条款与风控规则可能随时变化。
- 使用者应自行了解并遵守所属平台最新的《用户协议》《隐私政策》、robots.txt 及相关法律法规，合理控制请求频率，不得将本工具用于批量刷量、商业采集、内容搬运、绕过验证或其他侵害平台及第三方权益的行为。
- 请勿在公开仓库、截图或日志中泄露浏览器登录态（`.browser_profile`）、Cookie、账号等敏感信息。
- 因使用或无法使用本工具而产生的账号限制、封禁、数据丢失或其他任何直接或间接损失，均由使用者自行承担，项目作者不承担任何责任。
- 若相关平台认为本项目存在不当之处，请通过仓库 Issue 联系，作者将及时处理或下线相关内容。

## 目录结构

```
.
├─ bilibili_fav.py          # 命令行版主程序
├─ bilibili_fav_web.py      # 本地网页版后端
├─ bilibili-fav.user.js     # 油猴脚本版
├─ web/index.html           # 网页版前端页面
├─ config.json              # 配置文件
├─ requirements.txt         # Python 依赖
├─ 启动.bat                 # 命令行版启动脚本
├─ 启动网页版.bat           # 网页版启动脚本
├─ results/                 # 运行结果 CSV（已忽略）
└─ .browser_profile/        # 浏览器登录态（已忽略，勿提交）
```
