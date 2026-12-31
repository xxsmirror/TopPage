# TopPage

## Windows 开机自启（无黑框静默托盘）

1. 按 `Win + R`，输入 `shell:startup` 回车，打开当前用户的启动文件夹。
2. 右键 `e:\Space\TopPage\start_silent.vbs` →「创建快捷方式」，把快捷方式拖入启动文件夹。
3. 之后开机将静默缩进系统托盘，双击 `start_toppage.vbs` 可唤醒已有主窗口（单实例互斥锁防多开）。
