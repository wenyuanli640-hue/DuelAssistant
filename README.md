# 决斗助手

Windows 源码版需 Python 3.13（含 Tk）和 Pillow。在本目录运行 py -3.13 -m pip install -r requirements.txt 后，双击「决斗助手启动器.bat」。Windows 便携版已自带运行环境。

在设置中选择含 ygopro.exe 或 MDPro3.exe 的本机游戏目录。MDPro3 使用 Deck 和 Data/locales/zh-CN/cards.cdb。Windows 便携版自带本地服务端、卡库和脚本。源码版会查找已安装的 AI.Server.exe。只在允许辅助或自动对战的场合使用。初始界面无角色立绘和台词，主题包独立安装。

## 本地陪练与训练

在「模拟对手」选择 Bot 卡组，服务器填写 127.0.0.1，端口可用 27911，点击「开始陪练」。使用 MDPro3 时，进房后选择自己的卡组并准备。若已开房，直接连接该房间。自动训练在「Agent数据库」中选择对手卡组和对战局数。

便携版服务端来自 MyCard 的 YGOPro Server Mode 1.036.2。许可及源码位于 app/local_server，使用固定卡库和脚本。客户端新增的卡片可能超出该版本的支持范围。

## 实时建议

决斗精灵的 AI 辅助默认关闭。设置 Ollama 的完整生成接口地址或 OpenAI 兼容地址和模型后，按需开启。开启会向所选服务发送己方手牌和公开局面，可能产生费用。超时或操作后忽略旧回答。请勿分享运行后的配置文件或日志。

## Agent数据库

在「设计与优化」填写 Bot 名称、文件名，选择卡片、动作和条件后添加规则。也可用 AI 生成草稿。每副卡表启用一份规则，在「已安装bot」可重命名。

已保留内置 Bot、卡组、脚本、训练和路线样本。文字解析和对战评测可独立使用，MR5 对战不还原历史卡池。长路线需审核启用，未验证的规则不保证实战正确。

录像导入与路线验证额外需要 Node.js 和已安装依赖的 ygo-ai，设置 YGO_AI_HOME 指向含 skill/backend 和 skill/runtime 的项目根目录。求解器需自行准备相应授权的 ygo-combo-solver、BabelCDB 和 CardScripts，分别放在 app/决斗精灵/bin/combosolver.exe、app/决斗精灵/tools/BabelCDB-master、app/决斗精灵/tools/CardScripts-master。未附带这些第三方工具、游戏脚本和数据库。

发布前请确认拟分发内容的许可。运行后不要把整个应用目录直接提交到公开仓库。
