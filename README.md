# AudioStrip

**一条随音乐呼吸的桌面频谱条。**

贴在任务栏正上方的一条极细柱状频谱，随系统正在播放的声音实时跳动；金色进度线可以跟随酷狗等播放器的**真实播放位置**；设置面板是液态玻璃（磨砂玻璃 + 逐像素投影）风格，拖动滑杆即时生效。

![设置面板](docs/panel.png)

![宣传片封面](docs/promo-cover.png)

---

## 介绍视频（Apple 风格）

![介绍视频封面](docs/intro-cover.jpg)

- **视频**：`docs/intro.mp4` —— 1280×720 / 24fps / 约 32.8 秒，浅色 Apple 发布会风格，原创轻配乐（无旁白）。
- **可交互版**：`docs/intro.html` —— 浏览器打开自动循环播放；空格或点击画面暂停/播放，可拖动进度条；完全自包含单文件。
- **内容**：暖金频谱条 → 跟随真实播放 → 液态玻璃设置面板 → 配色/参数自定义 → 只在桌面出现 → 品牌收尾。

---

## 宣传片

- **视频**：`docs/promo.mp4` —— 1920×1080 / 30fps / 约 29 秒，H.264（yuv420p + faststart），可直接发微信、B 站或 X。
- **可交互版**：`docs/promo.html` —— 浏览器打开自动循环播放；空格暂停、`R` 重播、`F` 全屏；
  `promo.html?scene=3&still=1&t=4300` 可定格任意一帧。
- **重新导出**：`python tools/render_promo.py` —— 无头 Chrome 逐帧渲染（CDP）+ ffmpeg 编码，
  依赖 `websocket-client`、`imageio-ffmpeg`。

---

## 特性

- **细柱频谱**：240+ 根亚像素竖柱，单侧向上；已播放区压暗，未播放区亮白，中间是琥珀金进度线。
- **跟随真实播放**：通过 Windows SMTC（`Windows.Media.Control`）读系统当前媒体会话，酷狗在放什么，进度就走到哪；暂停冻结、切歌归零。
- **只在桌面出现**：其他应用在前台时自动隐藏（含 0.8s 迟滞防抖），鼠标穿透、不抢焦点，不挡窗口。
- **液态玻璃设置面板**：Win32 分层窗口 + `UpdateLayeredWindow`，真实圆角、外投影、逐像素半透明；卡片是叠在磨砂玻璃上的半透明白。**没有【应用】按钮**——拖动即写盘并通知条带立刻重载。
- **单文件、免安装**：PyInstaller 打包为 `AudioStrip.exe`，托盘常驻，可开机自启。

---

## 快速开始

### 直接运行（Windows 10 / 11）

1. 取 `AudioStrip.exe`（Release 或自行打包）
2. 双击运行，任务栏通知区出现金色图标
3. 右键托盘图标 → **设置…**（或双击 `AudioStrip Settings.lnk`）
4. 开机自启：托盘菜单，或面板【运行】页的开关

> 条带只在桌面（没有其他应用在前台）时显示；托盘菜单可临时隐藏。

### 从源码运行

```bash
pip install numpy soundcard pillow pystray ^
  winrt-runtime winrt-Windows.Foundation winrt-Windows.Foundation.Collections ^
  winrt-Windows.Media.Control winrt-Windows.Storage.Streams

python audiostrip.py        # 频谱条
python controlpanel.py      # 设置面板（等价于 audiostrip.py --settings）
```

打包（可选）：

```bash
pyinstaller --onefile --windowed --name AudioStrip --icon app.ico ^
  --collect-all winrt audiostrip.py
```

---

## 配置

所有参数都写在程序同目录的 `config.json`，保存后约 0.1 秒内自动热重载；面板里改则更即时。

| 键 | 说明 | 默认 |
| --- | --- | --- |
| `width` | `"full"` 或像素宽 | `"full"` |
| `height` | 条带总高（px） | `56` |
| `x` / `gapAboveTaskbar` | 水平位置（center/left/right）/ 距任务栏顶部的空隙 | `"center"` / `8` |
| `pitch` / `barRatio` | 柱距 / 柱宽比 | `6` / `0.36` |
| `barColor` / `goldColor` / `trackColor` | 柱体、已播放金、未播放轨道的颜色 | `#ece4d3` / `#f2c98b` / `#8d8a85` |
| `progress` | `follow`（跟随真实播放）/ `sweep`（自动走条）/ `fixed` / `off` | `sweep` |
| `sweepSeconds` / `fixedPos` | 走条一圈秒数 / 固定位置 | `45` / `0.35` |
| `playedDim` | 已播放区亮度倍数 | `0.30` |
| `glow` / `reflection` / `vignette` | 外发光 / 倒影 / 两端渐隐 | `1.0` / `0.6` / `1.0` |
| `smoothing` / `smoothBars` / `peakHold` | 时间平滑 / 横向平滑 / 峰值保持秒数 | `0.5` / `5` / `0` |
| `sensitivity` / `fps` / `idleHeight` | 灵敏度 / 帧率 / 静音待机高度 | `1.0` / `32` / `2` |
| `onlyOnDesktop` | 只在桌面显示 | `true` |

---

## 工作原理

- **音频**：`soundcard` 的 WASAPI loopback 抓"系统正在播放的声音"（酷狗、浏览器、任何播放器都行），48kHz / 1024 帧一块。
- **播放信息**：`winrt` 投影读 SMTC，后台线程 + asyncio 每 0.7s 轮询。酷狗不上报 `timeline`（position/end 恒为 0），所以进度按本地时钟估算：换歌归零、播放累加、暂停冻结，有真实时长就用真实时长。
- **频谱**：`numpy.rfft`（8192 点）→ 对数频带（45Hz–16kHz）→ 自适应峰值归一化 + 响度补偿 + 时间平滑。
- **绘制**：numpy 逐像素合成 BGRA（预乘 alpha），含细柱抗锯齿、外发光、倒影、进度线与已播放压暗。
- **窗口**：Win32 分层窗口 + `UpdateLayeredWindow`，真正的逐像素 alpha —— 贴任何壁纸都没有黑边。
- **面板**：同样是分层窗口，开窗前抓屏 → 高斯模糊 → 压暗加暖 → 叠高光 / 内阴影 / 1px 亮边；控件全部自绘（滑杆、开关、分段、色板），改动用 `PostMessage(WM_APP+2)` 让条带立刻重载。

---

## 已知限制

- 只显示在主屏；多屏不会自动铺满副屏。
- 跟随播放是**估算进度**：酷狗只给标题/歌手/播放状态，不给位置与时长，所以拖播放器自己的进度条不会让条带立刻跳（切歌才会归零）。
- 环境里若有持续的低电平音频流（被静音的播放器、会议软件），可能仍被判为"在播放"。
- 极密 + 高帧率（如 `pitch=2`、`fps=120`）会明显吃 CPU。
- 单文件 exe 首次启动需自解压，约 1–3 秒才出效果。
