# 安装 v0.3.17

这份源码面向能配置 WSL 的使用者。Windows 运行 Ego Lite 和播放器，名为 `Ubuntu-AI` 的 WSL2 发行版负责模型推理。先检查硬件，再下载约 25.32 GiB 的模型。可将仓库克隆到 Windows 本地磁盘，例如 `D:\youtube-mandarin-dub`。下文的 WSL 命令应在对应的 `/mnt/d/youtube-mandarin-dub` 目录执行，Windows 命令在同一仓库的 PowerShell 中执行。

## 1. 准备 Windows

安装 Ego Lite、64 位 Python 3.12、Git、Node.js 和 FFmpeg，将 `node` 与 `ffmpeg` 加入 PATH。在仓库根目录执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r setup/requirements/windows.txt
ffmpeg -version
node --version
wsl --list --verbose
wsl -d Ubuntu-AI -- /usr/lib/wsl/lib/nvidia-smi
```

WSL 应能使用 Windows 提供的 NVIDIA 驱动。正式流程需要启动前空闲显存达到 25 GiB。系统盘和模型盘还需为 Python 环境、推理缓存和每个视频的本地音频留出空间。

## 2. 准备 Ubuntu-AI

使用 WSL2 Ubuntu 24.04，在该发行版中提供 Python 3.11、uv、Git、FFmpeg、libsndfile、C/C++ 编译工具和可写的临时目录。当前推理入口在 `/srv/ai` 下查找依赖。全新环境可以在 Ubuntu 内运行：

```bash
sudo apt-get update
sudo apt-get install -y git ffmpeg libsndfile1 build-essential
sudo install -d -o "$(id -u)" -g "$(id -g)" /srv/ai
python3.11 --version
uv --version
bash setup/linux.sh
```

已有共享运行环境时，沿用目录所有权和已有驱动。安装脚本固定 IndexTTS 和 FireRedTTS3 的 SDK 提交，按用途建立四个独立的 Python 环境；既有包的版本冲突会显示在终端。环境文件记录开发机实际使用的版本。Python 软件包默认使用清华镜像，可显式指定 `PIP_INDEX_URL`。系统缺少 Python 3.11 或 uv 时，需先通过自己的系统包源安装。

| 目录 | 用途 |
| --- | --- |
| `/srv/ai/venvs/speech-transformers5` | Qwen 翻译、检查口语译文及重音词对应 |
| `/srv/ai/venvs/speech-tts28` | IndexTTS 中文语音合成 |
| `/srv/ai/venvs/speech-asr` | faster-whisper 英文对词 |
| `/srv/ai/venvs/speech-preprocess` | 分离环境音、人声和说话人特征 |

SDK 来源为 [IndexTeam 魔搭创空间](https://modelscope.cn/studios/IndexTeam/IndexTTS-2.5) 和 [FireRedTTS3](https://github.com/FireRedTeam/FireRedTTS3)。仅用已有 SDK 文件树复现时，请核对安装脚本中的提交号。

## 3. 按需获取模型

```bash
python3 setup/models.py list
python3 setup/models.py fetch
python3 setup/models.py verify
```

`fetch` 从魔搭读取清单中的固定版本，写入 `/srv/ai/models`。每个文件核对字节数和 SHA256，通过后才放到模型路径。再次运行会跳过校验通过的文件。如果原路径有内容不同的文件，脚本会报告路径，留给使用者处理。

WSL 网络受限时，也可以从 Windows 调用同一下载脚本，直接写入 WSL 模型目录。先确认发行版已启动，并且当前用户可写入该目录：

```powershell
py -3.12 setup/models.py fetch --root '\\wsl.localhost\Ubuntu-AI\srv\ai\models'
```

若所在文件系统不提供硬链接，请使用 Ubuntu 内的 `fetch`，或按 [models.json](../setup/models.json) 提供的镜像、相对路径和 SHA256 手动放置文件。手工安装 Demucs 时，另在 `demucs-htdemucs/htdemucs.yaml` 写入 `models: ['955717e8']`。

## 4. 准备参考声音

在 Ubuntu 中执行下列命令。它从上游仓库取得 8 段公开示例音频，在 CPU 上生成声线特征。下载、准备和使用样音前请核对各项目的使用条款。

```bash
CUDA_VISIBLE_DEVICES=-1 /srv/ai/venvs/speech-tts28/bin/python setup/voices.py
```

来源为 [FireRedAudio](https://github.com/FireRedTeam/FireRedAudio)、[Ming TTS](https://github.com/inclusionAI/Ming-3.0-tts) 和 [MiMo-Audio](https://github.com/XiaomiMiMo/MiMo-Audio)。已有这些固定版本的源码和示例时，可传 `--source-root DIR`；脚本按 [voice-sources.json](../setup/voice-sources.json) 和 `sources/mimo-audio-official/examples/` 查找并核验文件。

公开包不附带工作区中的试听录音。优先使用原片人声的流程与正式版一致。原片缺少清晰人声时，公开包默认用可从上游取得的普通话参考音之一补位。已有原版生成参考音的使用者，可把它放在 `voice-templates/scene-zh/classic.wav` 以复现原版的第一候选声线。程序会核验其 SHA256 为 `b02d311831b6b272f907fc0ef7f7c469e88db7f5fa942606c825c5620564603e`。

## 5. 加载扩展并使用

1. 在 Windows 双击 **启动Ego视频中文配音.cmd**。它为当前 Windows 用户登记本机消息宿主，并打开本地设置页。
2. 在 Ego Lite 的扩展管理页打开开发者模式，选择“加载未打包的扩展程序”，选仓库里的 **YouTube中文配音扩展** 文件夹。
3. 在扩展弹窗打开中文配音总开关。等到本机模型就绪后，打开带英文字幕的 YouTube 录播视频，根据弹窗状态开始配音。
4. 关闭总开关或退出浏览器后释放模型。若刚切换版本，请先在扩展管理页重新加载，再刷新视频页。

页面能播放原视频却没有中文时，先用 `verify` 检查模型，再查看最新的 `runs/youtube-player/switches/<本次启动>/`。其中的 `worker-error.json`、`model.log`、`translator.log` 和 `scene.log` 可帮助定位模型加载问题。网页字幕、网络取流和音频设备也会影响配音是否能播放。

## 开发验证

```bash
/srv/ai/venvs/speech-tts28/bin/python -m unittest discover -s scripts/youtube_player -p 'test_*.py'
node --test scripts/youtube_player/test_source_opening.mjs
```

发布检查覆盖了现有 WSL 运行环境的 Python 回归测试、浏览器原声读取的脚本测试、镜像文件清单、已安装权重的完整校验和参考音色准备。新电脑从零装好后的整段网页播放仍需要在目标机器上验证。
