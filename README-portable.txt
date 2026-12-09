Vibe AStock 2.1.7 免安装版（macOS Apple 芯片）

系统要求：macOS 14 或更新版本。
启动：双击 Start-VibeAStock.command。会开一个终端窗口，浏览器自动打开 http://127.0.0.1:5940；关掉那个窗口就退出。
端口：5940 被别的程序占用或被系统保留时，会自动换一个空闲端口，以窗口里显示的地址为准。已经开着一个 Vibe AStock 时会提示直接打开它。换了端口后，「接入 AI」里的模型 API 设置和对话记录要在新地址重新设置（存在浏览器里、按地址分开）；5940 空出来后重启就回到原来的。
第一次如果提示「无法验证开发者」：这个包没有代码签名。在终端运行 xattr -dr com.apple.quarantine 加上这个文件夹的路径，再双击启动。
数据：放在这个文件夹的 .local 里（交易流水、研究记录、设置都在这里）。访达默认不显示以点开头的文件夹，按 Command+Shift+.（句点）就能看到。
升级：下载新版本的包解压到新文件夹，把旧文件夹里的 .local 整个复制过去，再双击新文件夹里的启动文件。旧文件夹确认没问题后再删。
用过 Python 版 Vibe AStock（v1.x）：数据不在 .local 里。启动后到「接入 AI」页最下面点「从旧版导入」，先预览再导入。
AI：沿用你电脑上已登录的 Claude Code / Codex / WorkBuddy，或在设置页填模型 API。
新版提示：每天联网查一次 GitHub 上有没有新版本（只发送版本号；没查成隔一小时再试），可在「接入 AI」页最下面关掉。

Vibe AStock 2.1.7 portable (mac-arm64)

Requires macOS 14 or later.
Start: double-click Start-VibeAStock.command. A Terminal window opens and your browser goes to http://127.0.0.1:5940; close that window to quit.
Port: if 5940 is taken by another program or reserved by the system, a free port is picked automatically; use the address shown in that window. If Vibe AStock is already running, you are told to open that one instead. After a switch, the model API settings and chat history on the "接入 AI" page need to be set up again at the new address (they live in the browser and are kept per address); once 5940 is free again, a restart brings back the original ones.
If macOS says the developer cannot be verified: the package is not code-signed. In Terminal run xattr -dr com.apple.quarantine followed by this folder's path, then double-click again.
Data: kept in this folder's .local directory. Finder hides folders whose names start with a dot; press Command+Shift+. (period) to show them.
Upgrade: unzip the new package into a new folder, copy the old folder's .local into it, then start from the new folder. Delete the old folder once everything looks right.
Coming from the Python version (v1.x): its data is not in .local. After starting, use "从旧版导入" (import from the old version) at the bottom of the "接入 AI" page; it previews before importing.
Update notice: once a day the app asks GitHub whether a newer version exists (only the version number is sent; after a failed check it retries an hour later). Turn it off at the bottom of the "接入 AI" page.
