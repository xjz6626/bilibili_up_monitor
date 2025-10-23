# 哔哩哔哩UP主视频监控助手
# 智能监控任意B站UP主的新视频并推送通知，支持动态管理监控列表

from .main import BilibiliUpMonitor

# 确保模块正确导出插件类
export = BilibiliUpMonitor