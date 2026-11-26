# YouTube 本机中文配音

在 Ego Lite 打开带英文字幕的 YouTube 录播视频，点开扩展，就能用普通话听原视频。翻译和配音在自己的电脑上完成。切换视频可以复用已经加载的模型，关闭配音总开关会释放模型。

**v0.3.17** 是已在 Windows + WSL2 上跑通的高显存版本。短句对话会跟随原片接话，长句按语意分段，每段翻译时仍参考整句话。能取得清晰人声时，配音参考原片说话人的声音和重音，并保留分离出的环境声。

**8 GB 轻量版 v0.3.17.15** 由 CPU 运行 Hy-MT2-1.8B 翻译，显卡运行 VoxCPM2 配音。轻量版可单独安装，模型从魔搭另行下载或复用。8 GB 是目标显存，目前在 RTX 5090 上做过回放验证。[下载轻量版](https://github.com/FeyZha/youtube-mandarin-dub/releases/tag/lite-v0.3.17.15) · [轻量版安装说明](https://github.com/FeyZha/youtube-mandarin-dub/blob/lite-v0.3.17.15/docs/INSTALL.md)

## 运行条件

| 项目 | 已验证的配置 |
| --- | --- |
| 播放端 | Windows、Ego Lite、可用的默认音频输出、Windows 版 FFmpeg 和 Node.js |
| 推理端 | WSL2 Ubuntu 24.04，发行版名称为 `Ubuntu-AI`，Python 3.11，支持 CUDA 的 NVIDIA 显卡 |
| 显存 | 默认流程启动前检查至少 **25 GiB 空闲显存**。RTX 5090 上曾测得模型就绪时整卡占用约 27.4 GiB，含桌面和其他程序 |
| 下载量 | 当前模型清单共 **33 个文件，约 25.32 GiB**。Python、CUDA 运行库和第三方 SDK 另计 |
| 视频 | 已有英文字幕的 YouTube 录播视频，原声和字幕需要能正常访问 |

克隆仓库只会取得源代码和安装说明。首次安装时由使用者主动从魔搭下载模型。已经有同版本权重的机器可以直接核验并复用。

## 安装与开启配音

1. 按 [安装说明](docs/INSTALL.md) 准备 Windows 播放端和 WSL 推理环境。
2. 在 WSL 中运行 `python3 setup/models.py list` 查看文件和大小。运行 `python3 setup/models.py fetch` 才会开始下载。已有模型用 `python3 setup/models.py verify` 核验。
3. 准备本地参考音色后，在 Windows 双击仓库中的 **启动Ego视频中文配音.cmd**，按页面提示加载扩展。
4. 打开扩展的中文配音开关，等到模型就绪，再打开一个带英文字幕的 YouTube 视频，在弹窗中开始配音。

## 模型从哪里来

| 用途 | 模型及镜像 |
| --- | --- |
| 把英文对白译成口语中文、对应中英文重音词 | [Qwen3.5-9B](https://modelscope.cn/models/Qwen/Qwen3.5-9B) |
| 生成普通话语音 | [IndexTTS-2.5](https://modelscope.cn/models/IndexTeam/IndexTTS-2.5) |
| 定位英文单词的实际起止时间 | [faster-whisper-small](https://modelscope.cn/models/Systran/faster-whisper-small) |
| 分离人声和背景 | [HTDemucs 权重镜像](https://modelscope.cn/models/pengzhendong/uvr-demucs) |
| 比对说话人的声音 | [FireRedTTS3 的 CAMPPlus 组件](https://modelscope.cn/models/FireRedTeam/FireRedTTS3) |

下载清单还列出 IndexTTS 的声学编码器、声码器等配套文件。每项固定镜像版本、目标路径、字节数和 SHA256。软件只读取本机的权重。模型、上游 SDK 和公开示例录音各自适用上游许可。[完整文件清单](setup/models.json)

## 代码与本地数据

- [浏览器扩展](YouTube中文配音扩展) 负责配音开关、字幕和播放器进度。
- [本机后台](scripts/youtube_player) 负责翻译、原声分离、逐词对齐、语音生成和 Windows 播放。浏览器通过 Native Messaging 启动后台，本地 HTTP 服务监听 `127.0.0.1:17863`。
- 本机播放记录、字幕、音频和人物匹配数据放在 `runs/youtube-player/`。本地准备的音色存放在 `voice-templates/` 和 `sources/`。这些目录都在 Git 忽略清单内。

项目自有代码使用 [MIT 许可证](LICENSE)。上游下载地址与复现说明见[安装文档](docs/INSTALL.md)。
