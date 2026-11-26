# 安装 0.3.17.15 轻量版

需要 Windows、Ego Lite、可用的音频输出，以及 WSL2 Ubuntu 24.04。WSL 发行版须名为 `Ubuntu-AI`，能通过 Windows 的 NVIDIA 驱动使用 CUDA。把 ZIP 完整解压到固定目录，例如 `D:\youtube-mandarin-dub-lite`。以下 PowerShell 和 Ubuntu 命令都在这个目录执行，WSL 中对应 `/mnt/d/youtube-mandarin-dub-lite`。

## 1. 准备 Windows 播放端

安装 64 位 Python 3.12、Node.js、FFmpeg 和 Ego Lite，将 Node 和 FFmpeg 加入 PATH。在 PowerShell 中执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r setup/requirements/windows.txt
ffmpeg -version
wsl --list --verbose
wsl -d Ubuntu-AI -- /usr/lib/wsl/lib/nvidia-smi
```

## 2. 准备 WSL 推理环境

确保 `Ubuntu-AI` 内有 Python 3.11、uv、Git、FFmpeg、libsndfile 和编译工具，当前用户可以写入 `/srv/ai`。全新的环境可按下列步骤准备。已有共享目录时保留原有权限。安装或更新前先关闭轻量版的配音开关。

```bash
sudo apt-get update
sudo apt-get install -y git ffmpeg libsndfile1 build-essential
# 只在 /srv/ai 尚未建立时执行
if [ ! -d /srv/ai ]; then sudo install -d -o "$(id -u)" -g "$(id -g)" /srv/ai; fi
python3.11 --version
uv --version
bash setup/linux.sh
```

脚本会安装固定版本的 Python 环境和 FireRedTTS3 的说话人识别代码。CPU 翻译使用 `speech-transformers5`，显卡配音使用 `speech-voxcpm2`，英文对词和原声分离另用 `speech-asr` 和 `speech-preprocess`。`speech-tts28` 用于准备参考音色及数字处理。环境齐全时，可单独运行 `bash setup/lite-workers.sh` 更新轻量版工作脚本。推理入口位于 `/srv/ai/services/speech-project-8gb-vox`。

## 3. 单独取得模型和参考声音

在 Ubuntu 内执行。先看清单，已有同版本模型可以直接执行 `verify`。首次安装执行 `fetch`，它从魔搭的固定版本下载到 `/srv/ai/models`，并核对字节数和 SHA256。

```bash
python3 setup/models.py list
python3 setup/models.py fetch
python3 setup/models.py verify
CUDA_VISIBLE_DEVICES=-1 /srv/ai/venvs/speech-tts28/bin/python setup/voices.py
```

Windows 网络更适合访问镜像时，可在 PowerShell 执行 `py -3.12 setup/models.py fetch --root '\\wsl.localhost\Ubuntu-AI\srv\ai\models'`，其余步骤仍在 Ubuntu 中完成。若路径不支持所需的硬链接，请在 Ubuntu 中执行下载。

翻译和配音分别取自 [腾讯混元 Hy-MT2-1.8B](https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT2-1.8B) 和 [OpenBMB VoxCPM2](https://modelscope.cn/models/OpenBMB/VoxCPM2)。英文对词、原声分离和说话人比对所用的辅助文件也列在[模型清单](../setup/models.json)。

准备声音的脚本从上游获取公开样音并在本机生成特征，供原片人声不足时使用。已有对应的公开示例时，可向 `setup/voices.py` 传入 `--source-root DIR` 复用。两种版本分开解压时，需要在各自目录准备这些参考文件。[公开音色来源](../setup/voice-sources.json)

## 4. 登记并加载插件

1. 在 Windows 双击根目录的 **打开 VoxCPM2 轻量版.cmd**，为当前用户登记轻量版的消息宿主。
2. 打开 Ego Lite 的 `chrome://extensions/`，开启「开发者模式」，点击「加载未打包的扩展程序」，选择解压目录里的 **YouTube中文配音扩展**。
3. 在配音弹窗打开「自动配音」，服务就绪后播放带英文字幕的视频。原先已打开的视频页刷新一次。
4. 关闭总开关或退出浏览器会释放模型。移动安装目录后请重新登记并加载扩展。

开启配音时如果提示与深造播放器冲突，请先正常退出 SZPlayer。出现模型错误时，先运行模型校验，再查看安装目录下最新的 `runs/dubbing-8gb-vox-player/switches/<本次启动>/` 中的 `worker-error.json`、`model.log`、`translator.log` 和 `scene.log`。
