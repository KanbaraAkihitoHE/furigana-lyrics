# furigana-lyrics · 日文歌词假名注音工具

把 `.txt` 日文歌词转换成 **每个汉字上方都标好假名** 的排版文件（HTML + PDF），
适合打印成歌词本、做听力对照、或者复习读音。

A small Windows-friendly tool that turns Japanese lyrics (`.txt`) into
**furigana-annotated HTML / PDF** — every kanji gets its reading above it.
Chinese translation lines are detected and dropped automatically.

```
無限(むげん)に生(い)きたい        →   無限(むげん)に生(い)きたい
我想活到永远                          （中文行自动忽略）
```

![示例输出](docs/screenshot.png)

---

## 功能

| 功能 | 说明 |
|---|---|
| 汉字自动注音 | janome 词典分词取读音，送假名自动剥/补（`光る → 光(ひか)る`） |
| HTML / PDF 输出 | HTML 单文件可直接打印；PDF 走 Edge/Chrome 无头打印，A4 版式 |
| 中文行自动忽略 | 判定：这一行没有假名、只有汉字 |
| 批量转换 | 一个文件夹 → `标注版/<歌名>/`，每首一个同名文件夹 |
| 手动修订 | 生成后可逐词改读音，记为 `manual`，以后重跑仍保留 |
| 歌词自带注音 | `漢字(かな)` 形式优先采用，成品不留括号 |
| 简体字修正 | 混进来的简体字自动转成日文写法再注音（`间 → 間`） |
| 罗马字重复行 | `ららら` 后面跟 `LaLaLa` 时自动去重 |
| 可选：AI 校注 | 自备 OpenAI 兼容 Key，双模型 × 双顺序四判 |
| 可选：站点交叉验证 | 联网查 UtaTen 的官方振り仮名，默认**关闭** |

---

## 安装

需要 Python 3.8+（推荐 3.10+）。

```bash
git clone https://github.com/KanbaraAkihitoHE/furigana-lyrics.git
cd furigana-lyrics
pip install -r requirements.txt
```

导出 PDF 需要系统里有 **Microsoft Edge 或 Chrome**（Windows 自带 Edge 即可）。
不需要 PDF 可以忽略。

---

## 使用

### 命令行

```bash
# 单首：生成 HTML + PDF
python furigana_lyrics.py -i song.txt --pdf

# 批量：整个文件夹
python furigana_lyrics.py -i ./lyrics --pdf --workers 3

# 只预览（打印带 ruby 的纯文本）
python furigana_lyrics.py -i song.txt --print

# 直接从歌词链接抓取（ikuina.com）
python furigana_lyrics.py -i https://ikuina.com/lyrics/azusa/i-wish-azusa --pdf
```

### 图形界面

```bash
python furigana_lyrics.py
```

Windows 下也可以直接双击 `启动.bat`（出错会弹窗并写 `启动错误.log`）。

界面里有：

- **粘贴生成…**：把音乐平台「复制歌词」的内容整段粘进去，自动去掉标题/作词/作曲；
  也可以直接粘歌词页链接（ikuina）自动抓取正文
- **生成 / 仅预览 / 批量转换…**
- **修订读音…**：逐词改读音
- **使用说明**：内置帮助
- **AI 设置…**：接口地址 / 模型 / Key

### txt 怎么写

```
夜空に光る星を数えて
数着夜空中闪烁的星星
君の声を探していた
一直在寻找你的声音
```

- 中文行会被忽略（判定：没有假名、只有汉字）
- 空行 = 段落
- 编码自动识别：UTF-8 / Shift-JIS(CP932) / GB18030 / Big5
- 没填标题时，默认用文件名当标题（PDF 顶部会显示）

---

## 输出结构

单首和批量都会落到 `标注版/`：

```
歌词/
├─ 原文件/
│  ├─ song_a.txt
│  └─ song_b.txt
└─ 标注版/                 ← 自动生成
   ├─ song_a/
   │  ├─ song_a.假名.html
   │  ├─ song_a.假名.pdf
   │  └─ song_a.标注.json
   └─ song_b/…
```

---

## 可选功能

### 1. AI 校注（默认关闭）

复制 `ai_config.example.json` 为 `ai_config.json`，填任意 OpenAI 兼容接口：

```json
{
  "base_url": "https://api.deepseek.com/v1",
  "model": "deepseek-chat",
  "arbiter_model": "deepseek-chat",
  "api_key": "sk-your-key"
}
```

或直接在界面「AI 设置…」里填。不填就是纯离线词典注音。

> 密钥只保存在本机 `ai_config.json`，该文件已在 `.gitignore` 里，不会被提交。

### 2. 站点交叉验证（默认关闭）

用歌词首句去 [UtaTen](https://utaten.com/) 搜索官方标注的振り仮名，逐词比对：

- 一致 → 视为确认
- 不一致 → 交 AI 四判裁决（没配 Key 时以站点为准）
- 站点没有 → 跳过

开启方式（二选一）：

```bash
python furigana_lyrics.py -i song.txt --pdf --site
```

或在 `settings.json` 里写 `{"site": true}`。

结果会缓存在 `cache/`，同一首只请求一次。

> 该功能会访问第三方网站，请自行遵守对方的使用条款，不要高频批量抓取。

---

## 配置项

| 文件 | 作用 |
|---|---|
| `ai_config.json` | AI 接口地址 / 模型 / Key（可选） |
| `settings.json` | `{"out_root": "...", "site": true}`（可选） |
| `char_map.json` | 自动学到的「简体字→日文」映射缓存（自动生成） |

这些文件都不在仓库里，运行后自动生成。

---

## 目录结构

```
furigana-lyrics/
├─ furigana_lyrics.py   # 主程序：解析 / 注音 / 排版 / GUI / CLI
├─ ai_annotate.py       # 可选：AI 初标与四判裁决
├─ ruby_site.py         # 可选：UtaTen 抓取与对齐
├─ help_text.py         # 软件内置说明
├─ launcher.pyw         # Windows 启动器（异常弹窗）
├─ 启动.bat             # Windows 双击启动
├─ examples/
│  └─ sample_lyrics.txt # 自写示例歌词
├─ docs/
│  └─ 使用说明.md
├─ requirements.txt
└─ LICENSE
```

---

## 已知限制

- 人名、地名、生僻字可能取不到读音（原样显示，不注音）
- 送假名特别长的词，假名位置可能不完全贴合，可用「修订读音…」手动改
- PDF 依赖 Edge / Chrome 的无头打印，其它系统需要自行改 `html_to_pdf()`
- 只处理文本，不解析 `.lrc` / 图片 / 视频字幕

---

## 版权说明

- 本工具只做排版，**不附带任何歌词**；`examples/sample_lyrics.txt` 是为演示自写的内容
- 你处理的歌词版权归原作者与权利人，请确保自己有权使用
- 仓库不含任何 API Key、个人路径或用户数据

---

## License

[MIT](LICENSE)
