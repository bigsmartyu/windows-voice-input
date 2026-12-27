# 右 Ctrl 语音输入

在 Windows 输入框里，按住右边的 **Ctrl** 说普通话，松开就能把文字粘贴到光标处。想讲一整段，双击右 Ctrl，再按一次结束。平常照常使用自己的输入法。

Local Mandarin dictation for Windows. Hold Right Ctrl to dictate, or double-tap for hands-free recording. Speech recognition runs on your PC.

[下载最新版](https://github.com/bigsmartyu/windows-voice-input/releases/latest) · [反馈问题](https://github.com/bigsmartyu/windows-voice-input/issues) · [搭配使用飞书桌面日程](https://github.com/bigsmartyu/feishu-desktop-calendar)

![按下右 Ctrl 说话，松开后在输入框得到文字的操作演示](docs/dictation.png)

## 第一次运行

1. 在 Windows 10 或 11 上安装 [Python 3.12 64 位](https://www.python.org/downloads/windows/)，保留安装程序中的 Python 启动器。
2. 下载并解压项目到可写文件夹，双击 `start.cmd`。首次安装组件和下载语音模型需要网络。第一次请耐心等待下方出现「语音输入已就绪」。运行时请保留命令窗口。
3. 打开记事本，把光标放在空白行。按住右 Ctrl 说「明天下午三点，开个产品讨论会」，然后松开。等待识别完成。
4. 在右下角托盘菜单中可以暂停、恢复、打开设置或退出。运行一次后，也可双击 `background.cmd` 在后台启动。

| 操作 | 效果 |
| --- | --- |
| 按住右 Ctrl 再松开 | 输入一段短句 |
| 双击右 Ctrl，再按一次 | 连续录音，默认上限 10 分钟 |
| 录音中按 Esc | 取消本次录音 |
| 可选整理过程中按 Esc | 跳过整理，输入原文 |
| 单击右 Ctrl 或用右 Ctrl + C | 不提交语音 |

## 设置与隐私

- 默认按键触发麦克风，语音在本机用 [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 识别。短按和组合键产生的临时录音会丢弃。模型已完整缓存后可以离线使用。电脑没有可用的显卡运行环境时使用 CPU。
- 识别会创建临时 WAV，处理结束时清理。日志在 `.state` 目录，默认不记录识别正文。程序通过系统剪贴板写入，尝试恢复之前的文字或图片，其他格式可能丢失。剪贴板历史、云同步或目标软件仍可能保留文字。请勿用于密码等敏感输入。
- 首次启动生成 `voice_input.json`。从托盘打开设置，修改并保存，退出再启动。可在 `hotwords` 中填入专有名词，以顿号分隔。热键由 `hotkey_vk` 和 `hotkey_name` 控制，默认值为 163 和「右Ctrl」。
- 若想随 Windows 启动，运行成功后可将 `background.cmd` 的**快捷方式**放入 `shell:startup` 文件夹。移除快捷方式可取消自启。

### 可选的文字整理

两个模式默认都用 `raw`，原文直接输入。只有把 `hold_mode` 或 `double_tap_mode` 改成 `clean`（润色）或 `organize`（整理）才会请求你配置的本机服务。**项目不附带该服务**，无需配置即可正常听写。

程序向 `http://127.0.0.1:8766/api/quick` 发送 JSON，字段为 `text`、`mode`、`model`，期望收到含 `text` 字段的 JSON。端口可在 `workbench_port` 修改。兼容工作台的用户可通过环境变量 `VOICE_WORKBENCH_TOKEN` 设置登录凭据。请仅对可信服务启用，服务可能把文字转交外部模型。整理失败时会输入原文。

### 下载失败或识别很慢

- 如需指定本机模型，将环境变量 `VOICE_ASR_CPU_MODEL` 设为已下载的完整 faster-whisper 模型目录。默认 CPU 模型为 `small`。设 `VOICE_DEVICE=cpu` 可强制使用 CPU。显卡模型由 `VOICE_ASR_MODEL` 指定，默认使用 `mobiuslabsgmbh/faster-whisper-large-v3-turbo`，需自备匹配的 CUDA 库。设置 `HF_HUB_OFFLINE=1` 可禁止自动下载。
- 麦克风无响应时检查系统默认录音设备和桌面应用权限。部分软件会拦截粘贴，尤其是管理员窗口，建议先在记事本验证。
- 命令行运行 `start.cmd --check` 可自检按键、录音处理和取消逻辑，不调用真实麦克风、不粘贴文字。也可使用 Python 3.12 安装 `requirements.txt` 后运行 `python -m unittest -v` 和 `python voice_input.py`。

## 开源许可

项目代码采用 [MIT](LICENSE) 许可。依赖和下载的语音模型遵循各自的许可，仓库不包含模型权重或录音。
