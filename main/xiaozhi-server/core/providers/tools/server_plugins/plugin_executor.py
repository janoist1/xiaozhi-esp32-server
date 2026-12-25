"""服务端插件工具执行器"""

import asyncio
import functools
from copy import deepcopy
from contextvars import copy_context
from core import board, kids
from core.board import bag_view
from core.kids import chess
from core.agent_policy import CHESS_TOOLS, allowed
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler
from ..base import ToolType, ToolDefinition, ToolExecutor
from core.ota.voice import enabled as firmware_update_enabled
from core.portal.voice import ready as portal_ready
from core.providers.tools import tool_failure
from plugins_func.register import all_function_registry, module_func_map, Action, ActionResponse

# 插件专用线程池：不用 asyncio 默认池（DNS 解析、ASR、initialize_modules 等都在用），
# 避免慢插件打满默认池后拖垮所有协程的 DNS 解析和连接建立。
_PLUGIN_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="plugin")


class ServerPluginExecutor(ToolExecutor):
    """服务端插件工具执行器"""

    def __init__(self, conn: "ConnectionHandler"):
        self.conn = conn
        self.config = conn.config

    async def execute(
        self, conn: "ConnectionHandler", tool_name: str, arguments: Dict[str, Any], speaker=None
    ) -> ActionResponse:
        """执行服务端插件工具"""
        if not allowed(conn, ToolType.SERVER_PLUGIN, tool_name):
            return ActionResponse(action=Action.NOTFOUND)
        func_item = all_function_registry.get(tool_name)
        if not func_item or (tool_name == "tts_voice" and not self._tts_voice_enabled(conn)):
            return ActionResponse(
                action=Action.NOTFOUND, response=tool_failure.FAILED
            )

        try:
            # 根据工具类型决定如何调用
            func_type = getattr(func_item, "type", None)
            if func_type is not None and func_type.code in [3, 4, 5]:
                # CHANGE_SYS_PROMPT, SYSTEM_CTL, IOT_CTL (需要conn参数)
                if tool_name in ("family_memory", "voice_profile", board.KEEP):
                    from core.voiceid import VoiceTurn
                    arguments = dict(arguments, _voice=speaker if isinstance(speaker, VoiceTurn) else None)
                call = functools.partial(func_item.func, conn, **arguments)
            else:  # WAIT 等不传conn（含 type 未指定的插件）
                call = functools.partial(func_item.func, **arguments)

            if asyncio.iscoroutinefunction(func_item.func):
                result = await call()
            else:
                # 同步函数在 loop 线程上直接执行会卡住整个事件循环，放专用线程池。
                result = await asyncio.get_running_loop().run_in_executor(_PLUGIN_POOL, copy_context().run, call)
                # 兼容同步函数返回协程的写法
                if asyncio.iscoroutine(result):
                    result = await result

            return result

        except Exception as e:  # ai-robot: only its type in the log, the text may be private.
            conn.logger.bind(tag=__name__).warning(f"Tool {tool_name} failed: {type(e).__name__}")
            return ActionResponse(
                action=Action.ERROR,
                response="A tábla nem érhető el." if tool_name == "board_show" else tool_failure.FAILED,
            )

    def _expand_plugin_names(self, config_functions):
        """将模块级别的插件名展开为具体函数名。

        在一个 function 文件中可能注册多个 @register_function，
        配置中如果使用的是模块名（文件名），需要展开为具体的函数名列表。
        """
        if not isinstance(config_functions, list):
            try:
                config_functions = list(config_functions)
            except TypeError:
                return []

        expanded = []
        for name in config_functions:
            if name in module_func_map:
                # 模块名，展开为该模块下所有注册函数名
                expanded.extend(module_func_map[name])
            elif name in all_function_registry:
                # 精确匹配函数名，直接保留
                expanded.append(name)
            else:
                # 未知名称，保留原值（可能是 MCP 或其他工具）
                expanded.append(name)
        return expanded

    def _get_plugin_description(self, func_name):
        """获取插件函数的描述，优先精确匹配函数名，其次匹配模块名。"""
        plugins = self.config.get("plugins", {})
        # 精确匹配函数名
        if func_name in plugins:
            return plugins[func_name].get("description", "")
        # 通过 module_func_map 反向查找模块名
        for module_name, func_names in module_func_map.items():
            if func_name in func_names and module_name in plugins:
                return plugins[module_name].get("description", "")
        return ""

    def get_tools(self) -> Dict[str, ToolDefinition]:
        """获取所有注册的服务端插件工具"""
        tools = {}

        # 获取必要的函数
        necessary_functions = ["handle_exit_intent", "get_lunar", "story_tempo"]
        tts_voice_enabled = self._tts_voice_enabled(self.conn)
        if tts_voice_enabled:
            necessary_functions.append("tts_voice")  # ai-robot: per-device voice by voice (multi.py)
        if firmware_update_enabled(self.conn):
            necessary_functions.append("firmware_update")  # ai-robot: OTA status/offer for a verified robot

        # 获取配置中的函数
        config_functions = self.config["Intent"][
            self.config["selected_module"]["Intent"]
        ].get("functions", [])

        # 将模块级别的插件名展开为具体函数名（兜底机制）
        config_functions = self._expand_plugin_names(config_functions)

        # 合并所有需要的函数
        # Adding a set element can reorder unrelated tools and change the cached prompt.
        all_required_functions = list(set(necessary_functions + [n for n in config_functions if n not in (*board.TOOLS, "parent_sign_in")]))
        if getattr(self.conn, "intent_type", self.config["selected_module"]["Intent"]) == "function_call":
            all_required_functions += board.TOOLS
            if kids.enabled(self.conn):
                all_required_functions.append("start_mode")  # ai-robot: the model's way into the prepared modes
            if chess.available(self.conn):
                all_required_functions += CHESS_TOOLS  # ai-robot: get_functions() offers those of an open game only while it is open
            if portal_ready(self.conn):
                all_required_functions.append("parent_sign_in")  # ai-robot: the family portal

        for func_name in all_required_functions:
            if not allowed(self.conn, ToolType.SERVER_PLUGIN, func_name):
                continue
            if func_name == "tts_voice" and not tts_voice_enabled:
                continue
            if func_name == board.BAGS and not bag_view.available(self.conn):
                continue
            if func_name == "firmware_update" and not firmware_update_enabled(self.conn):
                continue
            func_item = all_function_registry.get(func_name)
            if func_item:
                # 从函数注册中获取描述（支持模块名和函数名的双层查找）
                description = deepcopy(func_item.description)
                fun_description = self._get_plugin_description(func_name)
                if fun_description is not None and len(fun_description) > 0:
                    if "function" in description and isinstance(
                        description["function"], dict
                    ):
                        description["function"][
                            "description"
                        ] = fun_description

                # 新闻插件：根据配置更新新闻源参数描述
                if func_name == "get_news_from_newsnow":
                    self._init_news_source_description(description, func_name)

                # ai-robot: per-household Home Assistant devices; hidden where the household has none.
                if not (self.config.get("voiceprint_local") or {}).get("enabled"):
                    if func_name == "voice_profile":
                        continue
                    if func_name == "family_memory":
                        description["function"]["parameters"]["properties"].pop("about_speaker", None)
                if func_name == "home_control":
                    from plugins_func.functions.home_control import tool_description

                    description = tool_description(self.conn)
                    if description is None:
                        continue
                # end ai-robot

                tools[func_name] = ToolDefinition(
                    name=func_name,
                    description=description,
                    tool_type=ToolType.SERVER_PLUGIN,
                )

        return tools

    def has_tool(self, tool_name: str) -> bool:
        """检查是否有指定的服务端插件工具"""
        return allowed(self.conn, ToolType.SERVER_PLUGIN, tool_name) and tool_name in all_function_registry and (
            tool_name != "tts_voice" or self._tts_voice_enabled(self.conn)
        )

    @staticmethod
    def _tts_voice_enabled(conn):
        config = conn.config
        name = (config.get("selected_module") or {}).get("TTS")
        section = (config.get("TTS") or {}).get(name) or {}
        return section.get("type") == "multi" and getattr(getattr(conn, "tts", None), "supports_tts_voice", False)

    def _init_news_source_description(self, description, func_name):
        """根据连接配置初始化新闻工具的参数描述"""
        news_sources = (
            self.config.get("plugins", {})
            .get(func_name, {})
            .get("news_sources", "")
        )
        if not news_sources:
            news_sources = "澎湃新闻;百度热搜;财联社"
        sources_str = news_sources.replace(";", "、")
        try:
            description["function"]["parameters"]["properties"]["source"][
                "description"
            ] = f"新闻源的标准中文名称，例如{sources_str}等。可选参数，如果不提供则使用默认新闻源"
        except (KeyError, TypeError):
            pass
