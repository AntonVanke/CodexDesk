# Codex Desk

适用于 Windows x64 和 Apple Silicon Mac 的 Codex 多账号工作台。记录当前登录账号，查看订阅、额度窗口、重置卡、项目和对话。DA14585 蓝牙小屏是可选附件。

[下载 Windows 应用、Mac 应用与屏幕固件](https://github.com/AntonVanke/CodexDesk/releases)

## 使用

1. 登录 Codex 桌面版。Windows 打开 `CodexDesk.exe`，Mac 解压后把 `Codex Desk.app` 拖入「应用程序」。点「记录当前账号」即可加入列表。绿色徽章表示当前账号，蓝色表示已记录，琥珀色表示临时。
2. 点击「验证账号」检查所有记录账号。当前账号通过在线额度查询验证，其他账号显示本机会话状态。本期订阅有效期来自匹配当前账号和工作区的 Codex 登录信息。缺少日期时可打开账单或在「管理 → 编辑账号」手动记录。「管理 → 从列表移除」保留数据，再次记录可恢复。
3. 右键 Windows 托盘图标，直接点击目标账号即可切换，勾号标记当前账号。工作台也可右键账号进行切换和管理。需要互通的账号填写相同的共享组名称。「切换」会保存进行中的本地对话、正常退出 Codex、切换原生登录会话并重新打开桌面端。等待审批、回答或操作结果待核实的对话在「交接」中处理。
4. 「项目 → 补齐缺失项目」按本机目录恢复项目和目标账号可访问的对话。项目目录需保留在原位置。
5. 小屏通过账号侧栏底部的「设置 → 蓝牙小屏」配对。输入屏幕显示的完整配对码即可连接。可在这里调整亮度、样式或手动升级固件。

单击 Mac 菜单栏或 Windows 托盘图标打开快捷账号面板。额度耗尽时，应用比较仍登录账号的 Codex 窗口，优先推荐最紧窗口剩余比例最高的账号。其他账号使用最近一次读取的数据，超过 24 小时或跨过窗口重置点的缓存需要重新核对。全部可判断的登录账号都耗尽时，优先推荐有可用重置卡、自然恢复等待最久的账号，等待时间相同时优先使用即将到期的卡。切换与使用重置卡由用户决定。

应用观察当前登录账号的额度和重置卡变化。Codex 确认可用后，默认在独立临时对话发送一次「请只回复 OK。」并重新读取服务端重置时间。首次读取建立基线，离线账号在下次成为当前账号后核对。可在「设置」关闭自动激活，账号概览显示最近一次激活结果。

账号清单及交接摘要保存在 Windows 的 `%LOCALAPPDATA%/CodexDesk/workspace.json` 或 Mac 的 `~/Library/Application Support/CodexDesk/workspace.json`。Mac 首次配对时在系统弹窗输入小屏 PIN。如需清理 Mac 的系统绑定，可在「系统设置 → 蓝牙」忽略设备。Windows 托盘与 Mac 菜单栏均可退出应用。应用只检查 GitHub 更新，下载和安装均由用户发起。

## 换电脑与解绑

屏幕仅保存一台电脑的蓝牙绑定。原电脑可用时，在设置中点击「解除配对」；原电脑不在时，使用屏幕当前显示的配对码在新电脑配对。新绑定替换原绑定。配对 PIN 在断开后更新；已绑定电脑通过保存的蓝牙密钥自动重连。

配对码前六位是设备编号，后六位是蓝牙 PIN。广播只包含设备编号。数据与固件升级服务需要经过认证的加密连接。

## 硬件

- AESL0240TC 二手屏，DA14585，320 × 240 LCD。
- 512 KiB SPI Flash，双镜像 SUOTA 无线升级。
- 配置存储：`0x7E000`；蓝牙绑定存储：`0x7F000`。
- 本固件的引脚和 LCD 初始化对应上述屏幕。

额度颜色：大于 70% 绿色，50–70% 黄色，20–50% 橙色，低于 20% 红色。

## 桌面应用构建

需要 Windows、Python 3.12：

```powershell
python -m pip install -r requirements-dev.txt
cd codex_status
python -m PyInstaller --noconfirm CodexDesk.spec
```

打包前将 Release 中的 `codex_status.img` 放入 `codex_status/build/`，或先自行构建固件。输出为 `codex_status/dist/CodexDesk.exe`。

## 固件构建

自行安装 Renesas DA145xx SDK 6.0.22.1401 和 LLVM Embedded Toolchain for Arm 17.0.1：

```powershell
$env:RENESAS_SDK = 'D:\SDK\6.0.22.1401'
$env:ARM_LLVM = 'D:\Tools\LLVMEmbeddedToolchainForArm-17.0.1-Windows-x86_64'
python codex_status/build.py
```

输出 `codex_status/build/codex_status.img`，在桌面应用的固件菜单中选择即可无线升级。首次安装本项目固件需要 SWD；之后通过应用升级。

SDK 本体未包含在仓库中。SDK 配置和链接脚本保留原版权声明。

## 数据来源

额度来自本机 Codex app-server 的 `account/rateLimits/read`。任务、提问和未读状态来自本机 Codex 会话记录和已读回执。账号凭据只由本机 Codex 使用；应用不会上传凭据或会话内容到 GitHub。
