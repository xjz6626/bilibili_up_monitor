import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional
# 核心改动：只导入 search
from bilibili_api import search

# 使用异步HTTP客户端
import httpx

# 导入AstrBot API
from astrbot.api.event import filter, AstrMessageEvent, MessageEventResult
from astrbot.api.star import Context, Star, register, StarTools
from astrbot.api import logger
from astrbot.core.message.message_event_result import MessageChain
from astrbot.api.message_components import Plain

@register("bilibili_up_monitor", "Custom", "哔哩哔哩UP主视频监控助手", "2.0.0", "https://github.com")
class BilibiliUpMonitor(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        # 插件名称和描述
        self.PLUGIN_NAME = "bilibili_up_monitor"
        self.PLUGIN_DESCRIPTION = "哔哩哔哩UP主视频监控助手"
        
        # 要监控的UP主ID和名称（可动态添加和删除）
        self.MONITORED_UPS = {
            "63231": "范式",
            "156489": "非洲将"
        }
        
        # 存储UP主最后发布视频的信息
        self.last_video_info = {}
        # 存储订阅用户列表
        self.subscribers = set()
        # 存储待推送的新视频通知
        self.pending_notifications = {}  # {user_id: [notification_messages]}
        # 上下文对象
        self.context = context
        # 后台任务引用
        self.check_task = None
        
        # 获取插件数据目录
        data_dir = StarTools.get_data_dir(self.PLUGIN_NAME)
        data_dir.mkdir(parents=True, exist_ok=True)
        self.CONFIG_FILE = data_dir / 'config.json'
        
        # 加载配置
        self.load_config()
        
        # 启动定时检查任务
        logger.info(f"{self.PLUGIN_NAME} 插件已初始化，开始监控 {len(self.MONITORED_UPS)} 个UP主")
        self.check_task = asyncio.create_task(self.check_new_videos())

    # 读取配置
    def load_config(self):
        if os.path.exists(self.CONFIG_FILE):
            try:
                with open(self.CONFIG_FILE, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                if 'last_video_info' in config:
                    self.last_video_info = config['last_video_info']
                if 'subscribers' in config:
                    self.subscribers = set(config['subscribers'])
                if 'pending_notifications' in config:
                    self.pending_notifications = config['pending_notifications']
                if 'monitored_ups' in config:
                    self.MONITORED_UPS = config['monitored_ups']
                logger.info(f"成功加载配置，当前订阅用户数量: {len(self.subscribers)}，监控UP主数量: {len(self.MONITORED_UPS)}")
            except Exception as e:
                logger.error(f"加载配置失败: {e}")
                self._create_default_config()
        else:
            self._create_default_config()

    # 创建默认配置
    def _create_default_config(self):
        config = {
            'last_video_info': {}, 
            'subscribers': [], 
            'pending_notifications': {},
            'monitored_ups': self.MONITORED_UPS
        }
        try:
            with open(self.CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(config, f, ensure_ascii=False, indent=2)
            logger.info("创建默认配置文件成功")
        except Exception as e:
            logger.error(f"创建默认配置文件失败: {e}")


    # ========================= 【第1步：修改此函数】 =========================
    async def search_bilibili_videos(self, keyword: str) -> List[Dict[str, Any]]:
        """
        使用 bilibili-api 搜索B站视频。
        本版本不带任何可选参数，完全依赖库的默认行为，并根据精确的JSON结构进行解析。
        """
        try:
            logger.info(f"开始使用 bilibili-api 进行视频搜索，关键词: {keyword}")

            search_result = await search.search(keyword=keyword)
            
            videos = []
            result_list = search_result.get("result", [])
            for item in result_list:
                if item.get("result_type") == "video":
                    videos = item.get("data", [])
                    break

            if not videos:
                logger.warning(f"bilibili-api 搜索关键词 '{keyword}' 没有找到任何视频结果。")
                return []

            formatted_videos = []
            for video in videos[:3]:
                duration_str = video.get("duration", "未知时长")
                if ":" in duration_str:
                    try:
                        parts = duration_str.split(':')
                        if len(parts) == 2:
                            minutes, seconds = map(int, parts)
                            duration_str = f"{minutes}分{seconds}秒"
                        elif len(parts) == 3:
                            hours, minutes, seconds = map(int, parts)
                            duration_str = f"{hours}小时{minutes}分{seconds}秒"
                    except (ValueError, TypeError):
                        pass

                play_count = video.get("play", 0)
                play_str = str(play_count)
                if isinstance(play_count, int) and play_count >= 10000:
                    play_str = f"{play_count / 10000:.1f}万"

                # --- 核心改动开始 ---
                # 同时保留原始时间戳和格式化后的字符串
                pubtimestamp = video.get("pubdate", 0)  # 这是原始数字时间戳
                pub_str = "未知日期"
                if pubtimestamp:
                    import datetime
                    dt = datetime.datetime.fromtimestamp(pubtimestamp)
                    pub_str = dt.strftime("%Y-%m-%d")
                # --- 核心改动结束 ---

                formatted_video = {
                    "title": video.get("title", "").replace("<em class=\"keyword\">", "").replace("</em>", ""),
                    "bvid": video.get("bvid", ""),
                    "url": f"https://www.bilibili.com/video/{video.get('bvid', '')}",
                    "author": video.get("author", "未知UP主"),
                    "mid": video.get("mid", ""),
                    "duration": duration_str,
                    "play_count": play_str,
                    "pubdate": pub_str,  # <--- 这是格式化后的字符串，用于显示
                    "pubtimestamp": pubtimestamp, # <--- 新增！这是原始数字，用于计算
                    "description": video.get("description", "")[:50] + "..." if len(video.get("description", "")) > 50 else video.get("description", "")
                }
                formatted_videos.append(formatted_video)
            
            logger.info(f"成功格式化 {len(formatted_videos)} 个 bilibili-api 视频搜索结果")
            return formatted_videos

        except Exception as e:
            import traceback
            logger.error(f"使用 bilibili-api 搜索B站视频失败: {e}\n{traceback.format_exc()}")
            return []

    # ========================= 【修改结束】 =========================
    # 新增指令：魔兽作业 (单条消息版本)
    @filter.command("魔兽作业")
    async def wow_homework_command(self, event: AstrMessageEvent):
        '''快捷指令，自动搜索“棕色尘埃2 魔兽”，并将结果合并为单条消息发送'''
        keyword = "棕色尘埃2 魔兽"
        try:
            # 1. 发送提示信息
            yield event.plain_result(f"🔍 正在搜索 '{keyword}' 作业，请稍候...")
            
            # 2. 调用核心搜索函数，它会返回一个包含最多3个视频信息的列表
            videos = await self.search_bilibili_videos(keyword)
            
            if not videos:
                yield event.plain_result(f"😔 没有找到关于 '{keyword}' 的作业\n💡 可能是最近还没有UP主更新哦")
                return
            
            # 3. 构建一个包含所有结果的、巨大的字符串
            reply_message = f"✅ 为您找到了最新的 '{keyword}' 作业 (共{len(videos)}条)：\n\n"
            for i, video in enumerate(videos, 1):
                reply_message += f"{i}. {video['title']}\n"
                reply_message += f"   👤 UP主: {video['author']}\n"
                reply_message += f"   📊 {video['play_count']}播放 | ⏱️ {video['duration']} | 📅 {video['pubdate']}\n"
                if video['description']:
                     reply_message += f"   📝 {video['description']}\n"
                # 在每条结果的末尾附上链接，并添加换行以分隔
                reply_message += f"   🔗 {video['url']}\n\n"
            
            # 4. 将合并后的单条长消息一次性发送出去
            yield event.plain_result(reply_message.strip())
                
        except Exception as e:
            logger.error(f"魔兽作业指令执行失败: {e}")
            yield event.plain_result(f"❌ 作业搜索失败: {str(e)}\n💡 请稍后重试")

    # ========================= 【第2步：修改此函数】 =========================
    @filter.command("公会战作业")
    async def guild_war_homework_command(self, event: AstrMessageEvent):
        '''快捷指令，搜索棕色尘埃2公会战，并筛选发送本月的作业'''
        keyword = "棕色尘埃2 公会战"
        try:
            yield event.plain_result(f"🔍 正在搜索 '{keyword}' 作业，并筛选本月内容...")
            
            videos = await self.search_bilibili_videos(keyword)
            
            if not videos:
                yield event.plain_result(f"😔 没有找到任何关于 '{keyword}' 的作业")
                return

            import datetime
            
            now = datetime.datetime.now()
            current_year = now.year
            current_month = now.month
            
            monthly_videos = []
            for video in videos:
                # --- 核心改动：使用新的 'pubtimestamp' 字段进行计算 ---
                pubdate_timestamp = video.get("pubtimestamp", 0) # <--- 使用新增的数字字段！
                if pubdate_timestamp:
                    video_date = datetime.datetime.fromtimestamp(pubdate_timestamp)
                    if video_date.year == current_year and video_date.month == current_month:
                        monthly_videos.append(video)
            
            if not monthly_videos:
                yield event.plain_result("💡 还没开始公会战 (或本月作业暂未更新)")
                return
            
            reply_message = f"✅ 为您找到了本月最新的 '{keyword}' 作rayed (共{len(monthly_videos)}条)：\n\n"
            for i, video in enumerate(monthly_videos, 1):
                # 显示时，我们仍然使用 "pubdate" 字段，因为它是格式化好的字符串
                reply_message += f"{i}. {video['title']}\n"
                reply_message += f"   👤 UP主: {video['author']}\n"
                reply_message += f"   📊 {video['play_count']}播放 | ⏱️ {video['duration']} | 📅 {video['pubdate']}\n"
                if video['description']:
                    reply_message += f"   📝 {video['description']}\n"
                reply_message += f"   🔗 {video['url']}\n\n"

            yield event.plain_result(reply_message.strip())
                
        except Exception as e:
            logger.error(f"公会战作业指令执行失败: {e}")
            yield event.plain_result(f"❌ 作业搜索失败: {str(e)}\n💡 请稍后重试")
    
    # 获取UP主最新视频信息（使用稳定的第三方API）
    async def get_latest_video(self, uid: int, name: str):
        """获取UP主最新视频信息"""
        
        # 方法1：使用第三方稳定API
        try:
            logger.info(f"尝试使用第三方API获取UP主 {name}({uid}) 的视频")
            url = "https://uapis.cn/api/v1/social/bilibili/archives"
            params = {
                "mid": uid,
                "orderby": "pubdate",  # 按发布时间排序
                "ps": 20,             # 获取20个视频
                "pn": 1               # 页码
            }
            
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            }
            
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params=params, headers=headers, timeout=15)
                
                if response.status_code == 200:
                    data = response.json()
                    logger.info(f"第三方API响应成功，返回 {len(data.get('videos', []))} 个视频")
                    
                    videos = data.get("videos", [])
                    if videos:
                        # 对于范式，过滤掉直播回放视频
                        if name == "范式":
                            filtered_videos = [v for v in videos if "直播回放" not in v.get("title", "")]
                            if filtered_videos:
                                video = filtered_videos[0]  # 取过滤后的第一个视频
                            else:
                                video = videos[0]  # 如果都是直播回放，还是取第一个
                        else:
                            video = videos[0]  # 其他UP主直接取最新的
                        
                        # 转换时间戳为可读格式
                        import datetime
                        publish_time = video.get("publish_time", 0)
                        if publish_time:
                            dt = datetime.datetime.fromtimestamp(publish_time)
                            # 中文星期
                            weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
                            weekday = weekdays[dt.weekday()]
                            time_str = dt.strftime(f"%Y年%m月%d日 {weekday} %H:%M")
                        else:
                            time_str = "未知时间"
                        
                        result = {
                            "title": video.get("title", ""),
                            "bvid": video.get("bvid", ""),
                            "url": f"https://www.bilibili.com/video/{video.get('bvid', '')}",
                            "description": f"播放量: {video.get('play_count', 0)}，时长: {video.get('duration', 0)}秒",
                            "created": video.get("publish_time", 0),
                            "pic": video.get("cover", ""),
                            "publish_time_str": time_str
                        }
                        logger.info(f"第三方API成功获取UP主 {name}({uid}) 的最新视频: {result['title']}")
                        return result
                    else:
                        logger.warning(f"第三方API返回空视频列表")
                        
        except Exception as e:
            logger.error(f"第三方API调用失败: {e}")
        
        # 方法2：备用 - B站官方arc/search API
        try:
            logger.info(f"尝试使用B站官方arc/search API获取UP主 {name}({uid}) 的视频")
            url = "https://api.bilibili.com/x/space/wbi/arc/search"
            params = {
                "mid": uid,
                "ps": 1,
                "pn": 1,
                "order": "pubdate",
                "platform": "web",
                "web_location": "1550101",
                "order_avoided": True
            }
            
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Referer": f"https://space.bilibili.com/{uid}/",
                "Origin": "https://space.bilibili.com"
            }
            
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params=params, headers=headers, timeout=15)
                
                if response.status_code == 200:
                    data = response.json()
                    logger.info(f"arc/search API响应: code={data.get('code')}, message={data.get('message', 'success')}")
                    
                    if data.get("code") == 0:
                        videos = data.get("data", {}).get("list", {}).get("vlist", [])
                        if videos:
                            video = videos[0]
                            result = {
                                "title": video.get("title", ""),
                                "bvid": video.get("bvid", ""),
                                "url": f"https://www.bilibili.com/video/{video.get('bvid', '')}",
                                "description": video.get("description", ""),
                                "created": video.get("created", 0),
                                "pic": video.get("pic", "")
                            }
                            logger.info(f"arc/search API成功获取UP主 {name}({uid}) 的最新视频: {result['title']}")
                            return result
                    else:
                        logger.warning(f"arc/search API返回错误 {data.get('code')}: {data.get('message')}")
                        
        except Exception as e:
            logger.error(f"arc/search API调用失败: {e}")
        
        # 方法3：尝试移动端API（最后备用）
        try:
            logger.info(f"尝试使用移动端 API 获取UP主 {name}({uid}) 的视频")
            url = "https://app.biliapi.com/x/v2/space/archive/cursor"
            params = {
                "vmid": uid,
                "ps": 1,
                "order": "pubdate"
            }
            
            headers = {
                "User-Agent": "Mozilla/5.0 (Linux; Android 10; SM-G975F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
                "Referer": f"https://space.bilibili.com/{uid}/"
            }
            
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params=params, headers=headers, timeout=15)
                
                if response.status_code == 200:
                    data = response.json()
                    logger.info(f"移动端API响应: code={data.get('code')}, message={data.get('message', 'success')}")
                    
                    if data.get("code") == 0:
                        videos = data.get("data", {}).get("item", [])
                        if videos:
                            video = videos[0]
                            result = {
                                "title": video.get("title", ""),
                                "bvid": video.get("bvid", ""),
                                "url": f"https://www.bilibili.com/video/{video.get('bvid', '')}",
                                "description": video.get("subtitle", ""),
                                "created": video.get("ctime", 0),
                                "pic": video.get("cover", "")
                            }
                            logger.info(f"移动端API成功获取UP主 {name}({uid}) 的最新视频: {result['title']}")
                            return result
                    else:
                        logger.warning(f"移动端API返回错误 {data.get('code')}: {data.get('message')}")
                        
        except Exception as e:
            logger.error(f"移动端API调用失败: {e}")
        
        # 如果所有API都失败，返回None而不是模拟数据
        logger.warning(f"所有API都失败，无法获取UP主 {name}({uid}) 的视频信息")
        return None

    # 获取UP主所有视频数据（用于/发送命令）
    async def get_all_videos(self, uid: int, name: str):
        """获取UP主的所有视频数据"""
        try:
            logger.info(f"获取UP主 {name}({uid}) 的所有视频数据")
            url = "https://uapis.cn/api/v1/social/bilibili/archives"
            params = {
                "mid": uid,
                "orderby": "pubdate",  # 按发布时间排序
                "ps": 20,             # 获取20个视频
                "pn": 1               # 第一页
            }
            
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            }
            
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params=params, headers=headers, timeout=15)
                
                if response.status_code == 200:
                    data = response.json()
                    videos = data.get("videos", [])
                    
                    if videos:
                        logger.info(f"成功获取UP主 {name}({uid}) 的 {len(videos)} 个视频")
                        
                        # 格式化视频列表
                        video_list = []
                        for i, video in enumerate(videos[:20], 1):  # 只显示前20个
                            # 转换时间戳为可读格式
                            import datetime
                            publish_time = video.get("publish_time", 0)
                            if publish_time:
                                dt = datetime.datetime.fromtimestamp(publish_time)
                                weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
                                weekday = weekdays[dt.weekday()]
                                time_str = dt.strftime(f"%m-%d %H:%M")
                            else:
                                time_str = "未知时间"
                            
                            video_info = f"{i}. {video.get('title', '')}\n   🔗 https://www.bilibili.com/video/{video.get('bvid', '')}\n   ⏰ {time_str}"
                            video_list.append(video_info)
                        
                        return video_list
                    else:
                        logger.warning(f"UP主 {name}({uid}) 没有视频")
                        return []
                        
        except Exception as e:
            logger.error(f"获取UP主 {name}({uid}) 视频数据失败: {e}")
            return []

    # 保存配置
    def save_config(self):
        config = {
            'last_video_info': self.last_video_info,
            'subscribers': list(self.subscribers),
            'pending_notifications': self.pending_notifications,
            'monitored_ups': self.MONITORED_UPS
        }
        try:
            with open(self.CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(config, f, ensure_ascii=False, indent=2)
            logger.info("配置保存成功")
        except Exception as e:
            logger.error(f"保存配置失败: {e}")

    # 订阅通知
    def subscribe_notifications(self, user_id: str) -> tuple[bool, str]:
        if user_id not in self.subscribers:
            self.subscribers.add(user_id)
            self.save_config()
            monitored_info = "\n".join([f"- {name}(UID:{up_id})" for up_id, name in self.MONITORED_UPS.items()])
            logger.info(f"用户 {user_id} 订阅了视频通知")
            return True, f"✅ 成功订阅哔哩哔哩UP主视频通知！\n\n📺 当前监控的UP主：\n{monitored_info}\n\n🔔 当他们发布新视频时，会第一时间通知你！"
        return False, "⚠️ 你已经订阅了视频通知"

    # 取消订阅通知
    def unsubscribe_notifications(self, user_id: str) -> tuple[bool, str]:
        if user_id in self.subscribers:
            self.subscribers.remove(user_id)
            self.save_config()
            logger.info(f"用户 {user_id} 取消订阅了视频通知")
            return True, "✅ 成功取消订阅视频通知"
        return False, "⚠️ 你没有订阅视频通知"

    # 添加监控UP主
    async def add_monitored_up(self, uid: str, name: str) -> tuple[bool, str]:
        """添加要监控的UP主"""
        if uid in self.MONITORED_UPS:
            return False, f"⚠️ UP主 {self.MONITORED_UPS[uid]}(UID:{uid}) 已经在监控列表中"
        
        # 必须提供昵称
        if not name:
            return False, "❌ 必须提供UP主昵称\n💡 用法: /订阅 UID 昵称"
        
        self.MONITORED_UPS[uid] = name
        self.save_config()
        logger.info(f"添加监控UP主: {name}(UID:{uid})")
        
        # 立即获取新UP主的最新视频信息并保存
        try:
            logger.info(f"正在初始化新UP主 {name}({uid}) 的视频信息...")
            latest_video = await self.get_latest_video(uid, name)
            if latest_video:
                self.last_video_info[uid] = latest_video
                self.save_config()
                logger.info(f"成功初始化UP主 {name}({uid}) 的最新视频: {latest_video['title']}")
                return True, f"✅ 成功添加监控UP主: {name}(UID:{uid})\n\n📺 当前监控 {len(self.MONITORED_UPS)} 个UP主\n🔄 已获取最新视频信息，开始监控新视频"
            else:
                logger.warning(f"无法获取UP主 {name}({uid}) 的视频信息")
                return True, f"✅ 成功添加监控UP主: {name}(UID:{uid})\n\n📺 当前监控 {len(self.MONITORED_UPS)} 个UP主\n⚠️ 暂时无法获取视频信息，将在后台继续尝试"
        except Exception as e:
            logger.error(f"初始化UP主 {name}({uid}) 视频信息失败: {e}")
            return True, f"✅ 成功添加监控UP主: {name}(UID:{uid})\n\n📺 当前监控 {len(self.MONITORED_UPS)} 个UP主\n⚠️ 初始化失败，将在后台继续尝试"

    # 移除监控UP主
    def remove_monitored_up(self, uid: str) -> tuple[bool, str]:
        """移除监控的UP主"""
        if uid not in self.MONITORED_UPS:
            return False, f"⚠️ UP主 UID:{uid} 不在监控列表中"
        
        name = self.MONITORED_UPS[uid]
        del self.MONITORED_UPS[uid]
        
        # 同时清理该UP主的最后视频信息
        if uid in self.last_video_info:
            del self.last_video_info[uid]
        
        self.save_config()
        logger.info(f"移除监控UP主: {name}(UID:{uid})")
        return True, f"✅ 成功移除监控UP主: {name}(UID:{uid})\n\n📺 当前监控 {len(self.MONITORED_UPS)} 个UP主"

    # 获取订阅状态和待推送通知
    def get_subscription_status(self, user_id: str) -> str:
        status_msg = ""
        
        if user_id in self.subscribers:
            monitored_info = "\n".join([f"- {name}(UID:{up_id})" for up_id, name in self.MONITORED_UPS.items()])
            status_msg = f"✅ 你已订阅视频通知\n\n📺 监控的UP主：\n{monitored_info}\n\n🔔 新视频会自动推送给你"
        else:
            status_msg = "❌ 你还没有订阅视频通知\n\n💡 发送 /范式订阅 来订阅通知"
        
        # 检查是否有待推送的通知
        if user_id in self.pending_notifications and self.pending_notifications[user_id]:
            notifications = self.pending_notifications[user_id]
            status_msg += f"\n\n🔔 你还有 {len(notifications)} 条未读通知：\n\n"
            status_msg += "\n\n".join(notifications)
            
            # 清空已显示的通知
            self.pending_notifications[user_id] = []
            self.save_config()
            
        return status_msg

    # 定时检查新视频（基于原插件实现）
    async def check_new_videos(self):
        """定时检查UP主是否发布新视频"""
        # 启动时等待30秒，避免与其他插件的API请求冲突
        await asyncio.sleep(30)
        
        while True:
            try:
                logger.debug(f"开始检查新视频，共 {len(self.MONITORED_UPS)} 个UP主")
                
                # 检查每个预设的UP主
                for up_id, up_name in self.MONITORED_UPS.items():
                    latest_video = await self.get_latest_video(up_id, up_name)
                    if latest_video:
                        # 检查是否是新视频
                        if up_id not in self.last_video_info or latest_video['created'] > self.last_video_info[up_id].get('created', 0):
                            logger.info(f"检测到UP主 {up_name}({up_id}) 发布了新视频: {latest_video['title']}")
                            
                            # 更新最后视频信息
                            self.last_video_info[up_id] = latest_video
                            self.save_config()
                            
                            # 通知所有订阅用户 - 修改为正确的消息发送方式
                            for user_id in self.subscribers:
                                try:
                                    # 构建消息内容
                                    message = f"🎉 UP主 {up_name} 发布了新视频！\n\n"
                                    message += f"📺 标题：{latest_video['title']}\n"
                                    message += f"🔗 链接：{latest_video['url']}\n"
                                    
                                    # 添加发布时间信息
                                    if latest_video.get('publish_time_str'):
                                        message += f"⏰ 发布时间：{latest_video['publish_time_str']}\n"
                                    
                                    if latest_video.get('description'):
                                        # 截取描述前100个字符
                                        desc = latest_video['description'][:100]
                                        if len(latest_video['description']) > 100:
                                            desc += "..."
                                        message += f"📝 简介：{desc}"
                                    
                                    # 发送消息 - 直接使用存储的user_id（已经是正确的session格式）
                                    message_chain = MessageChain()
                                    message_components = [Plain(message)]
                                    message_chain.chain = message_components
                                    await self.context.send_message(user_id, message_chain)
                                    
                                    logger.info(f"成功发送新视频通知给用户 {user_id}: {latest_video['title']}")
                                except Exception as e:
                                    logger.error(f"发送通知失败: {e}")
                                    # 发送失败时，将通知存储起来等待下次查询
                                    if user_id not in self.pending_notifications:
                                        self.pending_notifications[user_id] = []
                                    self.pending_notifications[user_id].append(message)
                            
                            # 保存配置
                            self.save_config()
                    else:
                        # 如果无法获取视频信息，记录但不发送通知
                        logger.debug(f"暂时无法获取UP主 {up_name}({up_id}) 的视频信息，跳过此次检查")
                    
                    # 在检查每个UP主之间增加延迟，避免API频率限制
                    await asyncio.sleep(5)  # 增加到5秒延迟
            except Exception as e:
                logger.error(f"检查新视频时出错: {e}")
            
            # 每15分钟检查一次
            logger.debug(f"检查完成，等待900秒后再次检查")
            await asyncio.sleep(900)

    # 辅助方法：从事件中获取用户ID（基于原插件实现）
    def _get_user_id_from_event(self, event: AstrMessageEvent) -> str:
        try:
            # 优先获取完整的session ID
            if hasattr(event, 'get_session_id'):
                session_id = event.get_session_id()
                if session_id:
                    logger.debug(f"从事件获取到session_id: {session_id}")
                    return str(session_id)
            
            # 如果无法获取session ID，尝试构造一个
            if hasattr(event, 'user_id'):
                user_id = str(event.user_id)
                # 检查是否已经是完整格式 (平台/用户ID/群组ID 或 平台/用户ID)
                if "/" in user_id:
                    logger.debug(f"用户ID已是完整格式: {user_id}")
                    return user_id
                else:
                    # 尝试获取更多信息来构造完整的session格式
                    platform = "星镜妆"  # 默认平台
                    group_id = None
                    
                    # 尝试获取群组信息
                    if hasattr(event, 'group_id') and event.group_id:
                        group_id = str(event.group_id)
                    elif hasattr(event, 'get') and event.get('group_id'):
                        group_id = str(event.get('group_id'))
                    elif hasattr(event, 'message_obj') and hasattr(event.message_obj, 'group_id'):
                        group_id = str(event.message_obj.group_id)
                    
                    if group_id and group_id != "None":
                        session_id = f"{platform}/{user_id}/{group_id}"
                    else:
                        session_id = f"{platform}/{user_id}"
                    
                    logger.debug(f"构造的session_id: {session_id}")
                    return session_id
                    
            elif hasattr(event, 'message_obj') and hasattr(event.message_obj, 'sender'):
                user_id = str(event.message_obj.sender.user_id)
                if "/" in user_id:
                    return user_id
                else:
                    return f"星镜妆/{user_id}"
                    
            elif hasattr(event, 'get'):
                user_id_str = str(event.get('user_id', ''))
                if user_id_str:
                    if "/" in user_id_str:
                        return user_id_str
                    else:
                        return f"星镜妆/{user_id_str}"
                        
        except Exception as e:
            logger.error(f"获取用户ID失败: {type(e).__name__}: {e}")
        
        return self._generate_stable_user_id(event)

    # 生成稳定的用户标识符（基于原插件实现）
    def _generate_stable_user_id(self, event: AstrMessageEvent) -> str:
        event_attributes = []
        
        if hasattr(event, 'message_id'):
            event_attributes.append(str(event.message_id))
        if hasattr(event, 'get'):
            if event.get('group_id'):
                event_attributes.append(f"group_{event.get('group_id')}")
            if event.get('discuss_id'):
                event_attributes.append(f"discuss_{event.get('discuss_id')}")
        if hasattr(event, 'message_str'):
            msg_content = event.message_str
            event_attributes.append(f"msg_{len(msg_content)}_{msg_content[:10]}")
        
        if not event_attributes:
            logger.warning("无法从事件中提取任何标识信息，使用随机生成的临时ID")
            return f"temp_{uuid.uuid4().hex[:8]}"
        
        combined_str = "_".join(event_attributes)
        stable_hash = hash(combined_str) & 0xFFFFFFFF
        stable_id = f"fallback_{stable_hash:08x}"
        logger.debug(f"为事件生成回退用户ID: {stable_id}")
        
        return stable_id

    # 搜索视频指令
    @filter.command("搜索")
    async def search_command(self, event: AstrMessageEvent):
        '''搜索B站视频。用法: /搜索 关键词'''
        message_str = event.message_str.strip()
        parts = message_str.split(maxsplit=1)  # 只分割一次，保持关键词完整
        
        if len(parts) < 2:
            yield event.plain_result("❌ 用法错误\n💡 /搜索 关键词\n💡 例如: /搜索 原神")
            return
        
        keyword = parts[1].strip()
        if not keyword:
            yield event.plain_result("❌ 请输入搜索关键词\n💡 例如: /搜索 原神")
            return
        
        try:
            # 发送搜索中的提示
            yield event.plain_result(f"🔍 正在搜索 '{keyword}'，请稍候...")
            
            # 执行搜索
            videos = await self.search_bilibili_videos(keyword)
            
            if not videos:
                yield event.plain_result(f"😔 没有找到关于 '{keyword}' 的视频\n💡 尝试使用其他关键词")
                return
            
            # 构建搜索结果消息
            reply = f"🔍 搜索结果 - '{keyword}' (共找到{len(videos)}个视频)\n\n"
            
            for i, video in enumerate(videos, 1):
                reply += f"{i}. {video['title']}\n"
                reply += f"   👤 UP主: {video['author']}\n"
                reply += f"   📊 {video['play_count']}播放 | ⏱️ {video['duration']} | 📅 {video['pubdate']}\n"
                reply += f"   🔗 https://www.bilibili.com/video/{video['bvid']}\n"
                if video['description']:
                    reply += f"   📝 {video['description']}\n"
                reply += "\n"
            
            reply += "💡 点击链接可直接观看视频"
            
            yield event.plain_result(reply)
            
        except Exception as e:
            logger.error(f"搜索命令执行失败: {e}")
            yield event.plain_result(f"❌ 搜索失败: {str(e)}\n💡 请稍后重试")

    # 订阅通知指令
    @filter.command("订阅")
    async def subscribe_command(self, event: AstrMessageEvent):
        '''订阅视频通知或添加监控UP主。用法: /订阅 或 /订阅 UID 昵称''' 
        message_str = event.message_str.strip()
        parts = message_str.split()
        
        if len(parts) == 1:  # 只有 /订阅
            user_id = self._get_user_id_from_event(event)
            success, reply = self.subscribe_notifications(user_id)
            yield event.plain_result(reply)
        elif len(parts) == 3:  # /订阅 UID 昵称
            uid = parts[1]
            name = parts[2]
            success, reply = await self.add_monitored_up(uid, name)
            yield event.plain_result(reply)
        else:
            yield event.plain_result("❌ 用法错误\n💡 /订阅 - 订阅通知\n💡 /订阅 UID 昵称 - 添加监控UP主（必须提供昵称）")

    # 取消订阅通知指令
    @filter.command("退订")
    async def unsubscribe_command(self, event: AstrMessageEvent):
        '''取消订阅通知或移除监控UP主。用法: /退订 或 /退订 UID'''
        message_str = event.message_str.strip()
        parts = message_str.split()
        
        if len(parts) == 1:  # 只有 /退订
            user_id = self._get_user_id_from_event(event)
            success, reply = self.unsubscribe_notifications(user_id)
            yield event.plain_result(reply)
        elif len(parts) == 2:  # /退订 UID
            uid = parts[1]
            success, reply = self.remove_monitored_up(uid)
            yield event.plain_result(reply)
        else:
            yield event.plain_result("❌ 用法错误\n💡 /退订 - 取消订阅通知\n💡 /退订 UID - 移除监控UP主")

    # 发送所有视频数据指令
    @filter.command("发送")
    async def send_all_videos_command(self, event: AstrMessageEvent):
        '''发送最新视频。用法: /发送 (所有UP主最新视频) 或 /发送 昵称 (指定UP主最新视频)'''
        message_str = event.message_str.strip()
        parts = message_str.split()
        
        if len(parts) == 1:  # 只有 /发送，发送所有UP主的最新视频
            if not self.MONITORED_UPS:
                yield event.plain_result("❌ 当前没有监控任何UP主\n💡 使用 /订阅 UID 昵称 来添加监控UP主")
                return
            
            reply = f"📺 所有监控UP主的最新视频 (共{len(self.MONITORED_UPS)}个)\n\n"
            
            for uid, name in self.MONITORED_UPS.items():
                try:
                    latest_video = await self.get_latest_video(uid, name)
                    if latest_video:
                        reply += f"🔸 {name}(UID:{uid}) 最新视频:\n"
                        reply += f"📺 {latest_video['title']}\n"
                        reply += f"🔗 {latest_video['url']}\n"
                        if latest_video.get('publish_time_str'):
                            reply += f"⏰ {latest_video['publish_time_str']}\n"
                        reply += "\n"
                    else:
                        reply += f"🔸 {name}(UID:{uid}) - ❌ 无法获取视频数据（可能UID不正确或网络问题）\n\n"
                except Exception as e:
                    reply += f"🔸 {name}(UID:{uid}) - 获取失败: {str(e)}\n\n"
                    logger.error(f"获取UP主 {name}({uid}) 视频失败: {e}")
            
            yield event.plain_result(reply)
            
        elif len(parts) == 2:  # /发送 昵称，发送指定UP主的最新视频
            target_name = parts[1]
            
            # 查找匹配的UP主
            found_uid = None
            found_name = None
            for uid, name in self.MONITORED_UPS.items():
                if name == target_name:
                    found_uid = uid
                    found_name = name
                    break
            
            if not found_uid:
                monitored_list = "、".join([name for name in self.MONITORED_UPS.values()])
                yield event.plain_result(f"❌ 找不到昵称为 '{target_name}' 的UP主\n\n📺 当前监控的UP主: {monitored_list}")
                return
            
            try:
                latest_video = await self.get_latest_video(found_uid, found_name)
                if latest_video:
                    reply = f"📺 {found_name}(UID:{found_uid}) 的最新视频:\n\n"
                    reply += f"📺 标题：{latest_video['title']}\n"
                    reply += f"🔗 链接：{latest_video['url']}\n"
                    if latest_video.get('publish_time_str'):
                        reply += f"⏰ 发布时间：{latest_video['publish_time_str']}\n"
                    if latest_video.get('description'):
                        desc = latest_video['description'][:100]
                        if len(latest_video['description']) > 100:
                            desc += "..."
                        reply += f"📝 简介：{desc}"
                else:
                    reply = f"❌ {found_name}(UID:{found_uid}) - 无法获取视频数据（可能UID不正确或网络问题）"
                    
                yield event.plain_result(reply)
                
            except Exception as e:
                yield event.plain_result(f"❌ 获取 {found_name}(UID:{found_uid}) 视频失败: {str(e)}")
                logger.error(f"获取UP主 {found_name}({found_uid}) 视频失败: {e}")
        else:
            yield event.plain_result("❌ 用法错误\n💡 /发送 - 获取所有UP主最新视频\n💡 /发送 昵称 - 获取指定UP主最新视频")

    # 检查新视频指令
    @filter.command("检查")
    async def check_new_videos_command(self, event: AstrMessageEvent):
        '''检查是否有新视频更新'''
        if not self.MONITORED_UPS:
            yield event.plain_result("❌ 当前没有监控任何UP主\n💡 使用 /订阅 UID [名称] 来添加监控UP主")
            return
        
        user_id = self._get_user_id_from_event(event)
        has_new_videos = False
        reply = "🔍 检查新视频结果:\n\n"
        
        for uid, name in self.MONITORED_UPS.items():
            try:
                latest_video = await self.get_latest_video(uid, name)
                if latest_video:
                    # 检查是否是新视频
                    if uid not in self.last_video_info or latest_video['created'] > self.last_video_info[uid].get('created', 0):
                        has_new_videos = True
                        # 更新最后视频信息
                        self.last_video_info[uid] = latest_video
                        
                        reply += f"🆕 {name} 有新视频！\n"
                        reply += f"📺 {latest_video['title']}\n"
                        reply += f"🔗 {latest_video['url']}\n"
                        if latest_video.get('publish_time_str'):
                            reply += f"⏰ {latest_video['publish_time_str']}\n"
                        reply += "\n"
                    else:
                        reply += f"✅ {name} - 没有更新\n"
                else:
                    reply += f"❌ {name} - 获取失败\n"
            except Exception as e:
                reply += f"❌ {name} - 检查失败: {str(e)}\n"
                logger.error(f"检查UP主 {name}({uid}) 失败: {e}")
        
        if has_new_videos:
            self.save_config()
            reply += "\n🔔 已更新最新视频记录"
        else:
            reply += "\n💤 所有UP主都没有新视频更新"
        
        yield event.plain_result(reply)

    # 查看订阅状态指令
    @filter.command("状态")
    async def status_command(self, event: AstrMessageEvent):
        '''查看监控状态和订阅状态'''
        user_id = self._get_user_id_from_event(event)
        
        # 监控UP主信息
        if self.MONITORED_UPS:
            monitored_info = "\n".join([f"- {name}(UID:{up_id})" for up_id, name in self.MONITORED_UPS.items()])
            reply = f"📺 当前监控 {len(self.MONITORED_UPS)} 个UP主：\n{monitored_info}\n\n"
        else:
            reply = "📺 当前没有监控任何UP主\n\n"
        
        # 订阅状态
        if user_id in self.subscribers:
            reply += "✅ 你已订阅视频通知"
        else:
            reply += "❌ 你还没有订阅视频通知\n💡 发送 /订阅 来订阅通知"
        
        # 检查是否有待推送的通知
        if user_id in self.pending_notifications and self.pending_notifications[user_id]:
            notifications = self.pending_notifications[user_id]
            reply += f"\n\n🔔 你还有 {len(notifications)} 条未读通知：\n\n"
            reply += "\n\n".join(notifications)
            
            # 清空已显示的通知
            self.pending_notifications[user_id] = []
            self.save_config()
        
        yield event.plain_result(reply)

    # 帮助指令
    @filter.command("帮助")
    async def help_command(self, event: AstrMessageEvent):
        '''查看视频监控插件的使用帮助'''
        monitored_info = "\n".join([f"- {name}(UID:{up_id})" for up_id, name in self.MONITORED_UPS.items()]) if self.MONITORED_UPS else "暂无"
        help_text = (
            "📺 哔哩哔哩UP主视频监控助手\n\n"
            "🔸 /发送 - 获取所有监控UP主的最新视频\n"
            "🔸 /发送 昵称 - 获取指定UP主的最新视频\n"
            "🔸 /搜索 关键词 - 搜索B站视频 (新功能)\n"
            "🔸 /检查 - 检查新视频，有新的发送，没有说明没更新\n"
            "🔸 /订阅 - 订阅视频通知\n"
            "🔸 /订阅 UID 昵称 - 添加监控UP主（必须提供昵称）\n"
            "🔸 /退订 - 取消订阅通知\n"
            "🔸 /退订 UID - 移除监控UP主\n"
            "🔸 /状态 - 查看监控和订阅状态\n"
            "🔸 /帮助 或 /help - 显示帮助信息\n\n"
            f"📺 当前监控的UP主 ({len(self.MONITORED_UPS)}个)：\n{monitored_info}\n\n"
            "⏰ 每15分钟自动检查一次新视频\n"
            "🔔 有新视频时会推送给已订阅的用户\n"
            "📢 范式的直播回放视频会自动过滤\n"
            "🔍 支持搜索B站全站视频内容\n\n"
            "💡 支持动态添加/移除UP主，智能过滤内容"
        )
        yield event.plain_result(help_text)

    # help 命令别名
    @filter.command("help")
    async def help_alias_command(self, event: AstrMessageEvent):
        '''显示哔哩哔哩UP主监控助手的帮助信息'''
        # 直接调用帮助命令的逻辑
        monitored_info = "\n".join([f"- {name}(UID:{up_id})" for up_id, name in self.MONITORED_UPS.items()]) if self.MONITORED_UPS else "暂无"
        help_text = (
            "📺 哔哩哔哩UP主视频监控助手\n\n"
            "🔸 /发送 - 获取所有监控UP主的最新视频\n"
            "🔸 /发送 昵称 - 获取指定UP主的最新视频\n"
            "🔸 /搜索 关键词 - 搜索B站视频 (新功能)\n"
            "🔸 /魔兽作业 - 搜索B站视频 (魔兽作业)\n"
            "🔸 /公会战作业 - 搜索B站视频 (公会战作业)\n"
            "🔸 /检查 - 检查新视频，有新的发送，没有说明没更新\n"
            "🔸 /订阅 - 订阅视频通知\n"
            "🔸 /订阅 UID 昵称 - 添加监控UP主（必须提供昵称）\n"
            "🔸 /退订 - 取消订阅通知\n"
            "🔸 /退订 UID - 移除监控UP主\n"
            "🔸 /状态 - 查看监控和订阅状态\n"
            "🔸 /帮助 或 /help - 显示帮助信息\n\n"
            f"📺 当前监控的UP主 ({len(self.MONITORED_UPS)}个)：\n{monitored_info}\n\n"
            "⏰ 每15分钟自动检查一次新视频\n"
            "🔔 有新视频时会推送给已订阅的用户\n"
            "📢 范式的直播回放视频会自动过滤\n"
            "🔍 支持搜索B站全站视频内容\n\n"
            "💡 支持动态添加/移除UP主，智能过滤内容"
        )
        yield event.plain_result(help_text)

    # 插件停用回调
    async def terminate(self):
        '''插件被卸载/停用时调用'''
        if self.check_task:
            self.check_task.cancel()
            try:
                await self.check_task
            except asyncio.CancelledError:
                logger.info("后台视频检查任务已成功取消")
        
        logger.info(f"{self.PLUGIN_NAME} 插件已停用，资源已清理")