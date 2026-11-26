# YouTube 本机中文配音 · 8GB 轻量版

在 Ego Lite 中打开有英文字幕的 YouTube 录播视频，用普通话听原片。轻量版 0.3.17.15 在 CPU 上用 Hy-MT2-1.8B 翻译，在 NVIDIA 显卡上用 VoxCPM2 以 BF16、10 步生成中文人声。优先参考原片说话人的声线，保留分离出的环境音。已准备好的视频可以复用本机缓存。

[下载 Windows 轻量版](https://github.com/FeyZha/youtube-mandarin-dub/releases/download/lite-v0.3.17.15/youtube-mandarin-dub-lite-0.3.17.15.zip) · [安装说明](docs/INSTALL.md) · [查看高显存完整版](https://github.com/FeyZha/youtube-mandarin-dub/tree/main)

### 安装和使用

1. 下载 ZIP，完整解压到一个固定的 Windows 文件夹。
2. 第一次使用时按安装说明准备 Windows 播放环境和 WSL2。模型由使用者从魔搭单独下载，或复用已有的同版本模型。下载清单共 21 个文件，约 **8.98 GiB**。软件依赖和缓存另计。
3. 双击 **打开 VoxCPM2 轻量版.cmd**，按提示在 Ego Lite 中加载 **YouTube中文配音扩展** 文件夹。
4. 打开扩展弹窗里的「自动配音」，等待服务就绪，打开带英文字幕的视频。关闭开关或浏览器后释放模型资源。与完整版同时安装时，一次开启一个配音扩展。

### 适用范围

8 GB 是轻量版的显存目标。开发机是 RTX 5090，在已有桌面占用的情况下，当前配置回放 Conan 访谈和 CS50 课程时，测得整卡峰值 **7.41–7.74 GiB**。尚未在实体 8 GB 显卡上验证。原声获取速度、CPU 性能和可用显存都会影响实际播放。遇到密集对白，配音有时仍需等待下一句合成。

Windows 本地服务监听 `127.0.0.1:18388`。轻量版有独立的扩展编号、消息宿主和缓存，播放记录放在安装目录下的 `runs/dubbing-8gb-vox-player/`。ZIP 提供浏览器扩展、Windows 服务、WSL 推理脚本和安装工具。模型和参考录音在首次配置时按需取得。

项目自有代码使用 [MIT 许可证](LICENSE)。模型和参考声音适用各自的上游条款。[固定版本的模型下载清单](setup/models.json)
