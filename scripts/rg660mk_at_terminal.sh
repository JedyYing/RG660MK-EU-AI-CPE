#!/bin/bash
# 桌面入口：启动 RG660MK AT 终端
cd "$HOME" || exit 1
python3 "$HOME/scripts/rg660mk_at_terminal.py"
echo
read -r -p "按回车关闭窗口"
