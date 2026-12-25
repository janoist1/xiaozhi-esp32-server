# ai-robot patch (mounted over core/connection.py): per-device profiles from core/households.py when no
# manager-api is used (LLM/ASR/TTS chosen by the device's household), and usage metering/limits
# (LLM calls, ASR seconds) per device and household. Search "ai-robot" for the changed spots.
import os
import sys
import copy
import json
import re
import uuid
import time
import queue
import asyncio
import threading
from contextvars import copy_context
from dataclasses import replace
from functools import cached_property
import traceback
import subprocess
import websockets
import opuslib_next
import numpy as np

from core.agent_policy import allowed, isolated
from core.device_scope import private_logs, services_for
from core.log_privacy import error_place
from core.utils.llm_guard import harden_llm_client, selected_llm_config
from core.utils.self_talk import FALLBACK, SelfTalk, self_talk
from core.utils.log_redact import redact, safe_headers
from core.utils.util import (
    extract_json_from_string,
    check_vad_update,
    check_asr_update,
)
from typing import Dict, Any
from contextlib import nullcontext
from collections import deque
from core.utils.modules_initialize import (
    initialize_modules,
    initialize_tts,
    initialize_asr,
)
from core.handle.reportHandle import report, enqueue_tool_report
from core.providers.tts.default import DefaultTTS
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from core.utils.dialogue import Message, Dialogue
from core.providers.asr.dto.dto import InterfaceType
from core.handle.textHandle import handleTextMessage
from core.handle.sendAudioHandle import send_tts_message
from core.providers.tools import tool_failure
from core.providers.tools.unified_tool_handler import UnifiedToolHandler
from plugins_func.functions.humor import get_riddle, tell_joke
from plugins_func.loadplugins import auto_import_modules
from plugins_func.register import Action, ActionResponse, all_function_registry, module_func_map
from core.auth import AuthenticationError
from config.config_loader import get_private_config_from_api
from core import board
from core.kids import board_offer, boards as kids_boards, chess, chess_board, entry as kids_entry, games as kids_games, group as kids_group, languages as kids_languages, listener as kids_listener, modes as kids_modes, quiz as kids_quiz, routines as kids_routines, state as kids_state  # ai-robot
from core.learning import lesson  # ai-robot
from core import households  # ai-robot
from core.providers.tts.dto.dto import ContentType, TTSMessageDTO, SentenceType
from core import direct, early_start, occasions, thinking_filler, thread_adapter, turn_repair
from core.utils import llm_select, thinking_look  # ai-robot
from config.logger import setup_logging, build_module_string, create_connection_logger
from config.manage_api_client import DeviceNotFoundException, DeviceBindException, generate_and_save_chat_title
from core.utils.prompt_manager import PromptManager
from core.utils.voiceprint_provider import VoiceprintProvider, UNKNOWN_SPEAKER_NAME
from core.utils.util import get_system_error_response
from core import voiceid
from core.utils import humor
from core.ota import consent
from core.utils import turn_record  # ai-robot: local turn observation
from core.utils import spoken_history  # ai-robot: abort cuts the history back to what was said
from core.utils import story_mode  # ai-robot
from core.utils import barge_in  # ai-robot
from core.utils import llm_request, textUtils, turn_timing, variety


TAG = __name__

# 未就绪期间最多缓冲约 15 秒音频（16k/16bit 单声道），超出丢最旧帧
PENDING_AUDIO_MAX_BYTES = 15 * 32000

# ASR 未能加载时下发给设备的提示
ASR_UNAVAILABLE_NOTICE = "语音识别暂不可用，请查看服务端日志"

auto_import_modules("plugins_func.functions")


_TOOL_OPEN = "<tool_call>"


def _split_tool_text(text):
    """Return speech, a possible partial opener, and the start of a framed call."""
    pos = text.find(_TOOL_OPEN)
    if pos >= 0:
        return text[:pos], "", text[pos:]
    pos = text.rfind("<")
    if pos >= 0 and _TOOL_OPEN.startswith(text[pos:]):
        return text[:pos], text[pos:], ""
    return text, "", ""


def _check_envelope_depth(value, depth=1):
    if isinstance(value, (dict, list)):
        if depth > 8:
            raise ValueError("Tool envelope too deep")
        for item in value.values() if isinstance(value, dict) else value:
            _check_envelope_depth(item, depth + 1)


def _text_tool_call(text):
    decoder = json.JSONDecoder(object_pairs_hook=board.unique_object)
    body = text[len(_TOOL_OPEN):].lstrip()
    data, end = decoder.raw_decode(body)
    if body[end:].strip() != "</tool_call>" or not isinstance(data, dict):
        raise ValueError("Invalid tool envelope")
    if data.get("type", "function") != "function":
        raise ValueError("Invalid tool type")
    keys = data.keys() - {"type"}
    if keys == {"function"} and isinstance(data["function"], dict):
        function = data["function"]
        if function.keys() != {"name", "arguments"}:
            raise ValueError("Invalid nested function")
        name = function["name"]
    elif keys == {"name", "arguments"} or keys == {"function", "arguments"}:
        function = data
        name = data.get("name", data.get("function"))
    else:
        raise ValueError("Invalid tool fields")
    if isinstance(function["arguments"], str):
        function["arguments"] = decoder.decode(function["arguments"])
    _check_envelope_depth(data)
    args = function["arguments"]
    if not isinstance(name, str) or not name or not isinstance(args, dict):
        raise ValueError("Invalid function call")
    if name == "direct_answer" and not isinstance(args.get("response"), str):
        raise ValueError("Invalid direct answer")
    return {"id": uuid.uuid4().hex, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}


class TTSException(RuntimeError):
    pass

# direct_answer 虚拟工具定义
# 不是真实工具，是路由机制：将"调不调工具"的二选一变为"调哪个"的多选，防止小模型误触发真实工具
class ConnectionHandler:
    _humor_closed = False
    device_key_verified = False  # The robot proved its own key, whether or not updates are on.
    drawing_to_delete = None  # the server's open question, see board_keep
    bag_to_remove = None  # another one, see bag_board and bag_show.asked_back()
    bag_chooser = None  # what the board shows of the LED bags, see core/board/bag_show.py

    @cached_property
    def _turn_lock(self):
        # All turn publishers (including wake, abort and TTS) use the setters below.
        return threading.Lock()

    def drop_pending(self):
        """Under the turn lock: nobody will hear what still waited. A move that the model was to announce has counted, so its picture is shown."""
        self._pending_riddle = None
        if ops := kids_boards.take_judged(self):
            try:
                self.loop.call_soon_threadsafe(kids_boards.publish, self, ops)
            except (AttributeError, RuntimeError):
                pass  # The loop is gone, and the board with it.
        self._pending_board = None

    @property
    def sentence_id(self):
        return self._sentence_id

    @sentence_id.setter
    def sentence_id(self, value):
        with self._turn_lock:
            self.previous_sentence_id, self._sentence_id = getattr(self, "_sentence_id", None), value
            self._humor_cancelled = False
            self._humor_starter = False
            self.drop_pending()

    @property
    def client_abort(self):
        return self._client_abort

    @client_abort.setter
    def client_abort(self, value):
        with self._turn_lock:
            self._client_abort = value
            if value:
                self._humor_cancelled = True
                self.drop_pending()  # A question that was heard stays open.
                if self._humor_starter:
                    # Azure sends the caption first. Only packets sent for this turn count as heard.
                    flow = getattr(self, "audio_flow_control", {})
                    if flow.get("sentence_id") != self.sentence_id or not flow.get("packet_count"):
                        self.active_riddle = self.last_humor = None

    def __init__(
            self,
            config: Dict[str, Any],
            _vad,
            _asr,
            _llm,
            _memory,
            _intent,
            server=None,
            scope=None,
    ):
        self.scope = scope
        self.services = services_for(scope) if scope else turn_record.services
        self.common_config = config
        self.config = copy.deepcopy(config)
        self.session_id = str(uuid.uuid4())
        self.logger = setup_logging()
        self.server = server  # 保存server实例的引用

        self.need_bind = False  # 是否需要绑定设备
        self.bind_completed_event = asyncio.Event()
        self.bind_code = None  # 绑定设备的验证码
        self.last_bind_prompt_time = 0  # 上次播放绑定提示的时间戳(秒)
        self.bind_prompt_interval = 60  # 绑定提示播放间隔(秒)

        self.read_config_from_api = self.config.get("read_config_from_api", False)

        self.websocket: websockets.ServerConnection | None = None
        self.headers = None
        self.device_id = None
        self.client_ip = None
        self.prompt = None
        self.welcome_msg = None
        self.max_output_size = 0
        self.chat_history_conf = 0
        self.audio_format = "opus"
        self.sample_rate = 24000  # 下行采样率，连接建立后取配置值

        # 客户端状态相关
        self.client_abort = False
        self.client_is_speaking = False
        self.client_listen_mode = "auto"
        self.client_aec = False  # 是否启用了服务端AEC

        # 线程任务相关
        self.loop = None  # 在 handle_connection 中获取运行中的事件循环
        self.stop_event = threading.Event()
        self.executor = ThreadPoolExecutor(max_workers=5, initializer=private_logs.set,
                                           initargs=(isolated(self),))

        # 添加上报线程池
        self.report_queue = queue.Queue()
        self.report_thread = None
        # 未来可以通过修改此处，调节asr的上报和tts的上报，目前默认都开启
        self.report_asr_enable = self.read_config_from_api
        self.report_tts_enable = self.read_config_from_api

        # 依赖的组件
        self.vad = None
        self.asr = None
        self.tts = None
        self._asr = _asr
        self._vad = _vad
        self.llm = _llm
        self.memory = _memory
        self.intent = _intent

        # 为每个连接单独管理声纹识别
        self.voiceprint_provider = None
        self.early_draft = self.early_reader = self.early_turn = None

        # vad相关变量
        self.client_audio_buffer = bytearray()
        self._pcm_odd_logged = False  # 奇数日志只记一次
        self.client_have_voice = False
        self.client_voice_window = deque(maxlen=5)
        self.first_activity_time = 0.0  # 记录首次活动的时间（毫秒）
        self.last_activity_time = 0.0  # 统一的活动时间戳（毫秒）
        self.vad_last_voice_time = 0.0  # 记录用户最后一次说话的时间（毫秒）
        self.client_voice_stop = False
        self.last_is_voice = False

        # asr相关变量
        # 因为实际部署时可能会用到公共的本地ASR，不能把变量暴露给公共ASR
        # 所以涉及到ASR的变量，需要在这里定义，属于connection的私有变量
        self.asr_audio = []  # 存储PCM帧列表，供VAD和ASR共享
        self.asr_audio_queue = queue.Queue()
        self._asr_ready = False  # 未就绪期间缓冲音频帧
        self._asr_load_failed = False  # 初始化已失败（区别于仍在加载）
        self._pending_audio_bytes = 0  # 未就绪阶段已缓冲的音频字节数
        self._pending_audio_lock = threading.Lock()
        self._pending_voice_stop = False  # 未就绪阶段收到的 stop，就绪后补识别
        self.current_speaker = None  # 当前说话人展示名
        self.introduced_speakers = set()  # 已"首次引入"的说话人，控制只在首轮带名字
        self.system_introduced_speakers = set()  # 已在 system 注入过身份的说话人，控制 system 身份只首轮出现

        # llm相关变量
        self.dialogue = Dialogue()
        self.active_riddle = None
        self.last_humor = None
        self.lesson = None
        self.kids_waits = False  # this turn is ordinary talk, and what the question was asked for still waits
        self.kids_person = self.kids_question = self.kids_story = self.storyboard = None
        self.kids_asked = self.kids_tale = False
        self.occasion, self.occasion_unsaid = None, 0  # core/occasions.py
        self.story_told = None  # whether the last tale of this conversation had the rules for a child, None: there was none
        self.told_own_name = False  # by a line of the server, which the dialogue does not show
        self.kids_players_sid = None  # the turn in which the model has named players
        self.kids_group = None  # several children playing in turn (core/kids/group.py)
        self.kids_board = None  # what this conversation knows about the board (core/kids/board_offer.py)
        self.kids_left = None  # the finished game whose offer of another round got another answer
        self.kids_level = None  # (age band, steps) after "Nehezebbet!"
        self.kids_board_level = 0  # the steps in tic-tac-toe and memory while the age is unknown
        self.kids_warmed_up = False  # tic-tac-toe with an unknown age: a round was won or drawn, or a harder one wished for
        self.kids_confirm = None  # (turn, the judged move) for a right answer beside a wish that the model carries out
        self.kids_judged = None  # (turn, the server's reply) of a move whose result the model speaks
        self._judged_begun = None  # the turn in which the model began to say it in a direct_answer
        self._judged_preamble = None  # what the model had said before the move was judged
        self._refused_move = None  # the turn in which the model has to answer without start_mode
        self._mode_opening = None  # (turn, first words) of a mode that the model started
        self.kids_quiz_hard = self.kids_quiz_band = self.kids_language = self.foreign_speech = None

        # tts相关变量
        self.sentence_id = None
        self._phrase_turns = {}
        self.turn_t = {}  # ai-robot: shared with streaming ASR for the lifetime of the connection
        # 处理TTS响应没有文本返回
        self.tts_MessageText = ""

        # iot相关变量
        self.iot_descriptors = {}
        self.func_handler = None

        self.cmd_exit = self.config["exit_commands"]

        # 是否在聊天结束后关闭连接
        self.close_after_chat = False
        self.load_function_plugin = False
        self.intent_type = "nointent"

        self.timeout_seconds = (
                int(self.config.get("close_connection_no_voice_time", 120)) + 60
        )  # 在原来第一道关闭的基础上加60秒，进行二道关闭
        self.timeout_task = None

        # {"mcp":true} 表示启用MCP功能
        self.features = None

        # 标记连接是否来自MQTT
        self.conn_from_mqtt_gateway = False

        # 初始化提示词管理器
        self.prompt_manager = None if isolated(self) else PromptManager(self.config, self.logger)
        if isolated(self):
            self.change_system_prompt(self.config["prompt"])

        # 初始化通话状态
        self.calling = False
        # 标记当前是否为来电接听模式
        self.incoming_call = None

    async def handle_connection(self, ws: websockets.ServerConnection):
        try:
            # 获取运行中的事件循环（必须在异步上下文中）
            self.loop = asyncio.get_running_loop()

            # 获取并验证headers
            self.headers = dict(ws.request.headers)
            real_ip = self.headers.get("x-real-ip") or self.headers.get(
                "x-forwarded-for"
            )
            if real_ip:
                self.client_ip = real_ip.split(",")[0].strip()
            else:
                self.client_ip = ws.remote_address[0]
            self.logger.bind(tag=TAG).info(
                f"{redact(self.client_ip)} conn - Headers: {safe_headers(self.headers)}"
            )

            self.device_id = self.scope.device_id if isolated(self) else self.headers.get("device-id", None)
            if voiceid.enabled(self):
                voiceid.household(self, self.common_config)
            if self.services:  # Only authenticated sockets reach here.
                self.services.devices.connect(self.device_id, self.client_ip)
            if self.device_id:
                board.hub.board(self.device_id, board.assignment(self.scope)).reset(self.session_id)
                chess_board.arrived(self)
            turn_record.connected(self)  # ai-robot: admin device MCP calls (audio tuning)

            # 认证通过,继续处理
            self.websocket = ws

            # 检查是否来自MQTT连接
            request_path = ws.request.path
            self.conn_from_mqtt_gateway = not isolated(self) and request_path.endswith("?from=mqtt_gateway")
            if self.conn_from_mqtt_gateway:
                self.logger.bind(tag=TAG).info("连接来自:MQTT网关")

            # 初始化活动时间戳
            self.first_activity_time = time.time() * 1000
            self.last_activity_time = time.time() * 1000

            # 启动超时检查任务
            self.timeout_task = asyncio.create_task(self._check_timeout())

            # 启动AEC缓存清理任务
            self._aec_cache_cleanup_task = asyncio.create_task(self._check_aec_cache_expiry())

            # config 已是连接级 deepcopy，浅拷贝仅隔离顶层键
            self.welcome_msg = {**self.config["xiaozhi"], "session_id": self.session_id}

            # 从配置中读取采样率
            self.sample_rate = self.welcome_msg["audio_params"]["sample_rate"]
            self.logger.bind(tag=TAG).info(f"配置输出音频采样率为: {self.sample_rate}")

            # 在后台初始化配置和组件（完全不阻塞主循环）
            asyncio.create_task(self._background_initialize())

            try:
                async for message in self.websocket:
                    await self._route_message(message)
            except websockets.exceptions.ConnectionClosed as e:
                # ai-robot: say who closed and how (1006 = no close frame: the TCP/tunnel stream dropped).
                rcvd, sent = getattr(e, "rcvd", None), getattr(e, "sent", None)
                self.logger.bind(tag=TAG).info(
                    f"客户端断开连接 (rcvd={getattr(rcvd, 'code', None)} {getattr(rcvd, 'reason', '') or ''} "
                    f"sent={getattr(sent, 'code', None)} rcvd_then_sent={getattr(e, 'rcvd_then_sent', None)} "
                    f"{type(e).__name__})"
                )

        except AuthenticationError as e:
            self.logger.bind(tag=TAG).error(f"Authentication failed: {str(e)}")
            return
        except Exception as e:
            stack_trace = traceback.format_exc()
            self.logger.bind(tag=TAG).error(f"Connection error: {str(e)}-{stack_trace}")
            return
        finally:
            consent.end(self)
            try:
                await self._save_and_close(ws)
            except Exception as final_error:
                self.logger.bind(tag=TAG).error(f"最终清理时出错: {final_error}")
                # 确保即使保存记忆失败，也要关闭连接
                try:
                    await self.close(ws)
                except Exception as close_error:
                    self.logger.bind(tag=TAG).error(
                        f"强制关闭连接时出错: {close_error}"
                    )

    async def _save_and_close(self, ws):
        """保存记忆并关闭连接"""
        voiceid.disconnect(self)
        try:
            # 守护线程1：独立生成标题（不依赖记忆模型）
            # 仅在服务端开启 chat_history 上报时才触发标题生成，
            # 否则服务端无法按 session_id 反查到对应的 agent/chat_history，
            # 会抛出"智能体未找到"错误
            if self.session_id and self.chat_history_conf != 0:
                def generate_title_task():
                    try:
                        loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(loop)
                        loop.run_until_complete(
                            generate_and_save_chat_title(self.session_id)
                        )
                    except Exception as e:
                        self.logger.bind(tag=TAG).error(f"生成标题失败: {e}")
                    finally:
                        try:
                            loop.close()
                        except Exception:
                            pass

                threading.Thread(target=generate_title_task, daemon=True).start()

            # 守护线程2：走老流程记忆保存（仅记忆，不含标题）
            if self.memory:
                # 使用线程池异步保存记忆
                memory, session = self.memory, self.session_id
                messages = voiceid.memory_messages(self, list(self.dialogue.dialogue))

                def save_memory_task():
                    try:
                        # 创建新事件循环（避免与主循环冲突）
                        loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(loop)
                        loop.run_until_complete(
                            memory.save_memory(messages, session)
                        )
                    except Exception as e:
                        self.logger.bind(tag=TAG).error(f"保存记忆失败: {e}")
                    finally:
                        try:
                            loop.close()
                        except Exception:
                            pass

                # 启动线程保存记忆，不等待完成
                threading.Thread(target=copy_context().run, args=(save_memory_task,), daemon=True).start()
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"保存记忆失败: {e}")
        finally:
            # 立即关闭连接，不等待记忆保存完成
            try:
                await self.close(ws)
            except Exception as close_error:
                self.logger.bind(tag=TAG).error(
                    f"保存记忆后关闭连接失败: {close_error}"
                )

    async def _discard_message_with_bind_prompt(self):
        """丢弃消息并检查是否需要播放绑定提示"""
        current_time = time.time()
        # 检查是否需要播放绑定提示
        if current_time - self.last_bind_prompt_time >= self.bind_prompt_interval:
            self.last_bind_prompt_time = current_time
            # 复用现有的绑定提示逻辑
            from core.handle.receiveAudioHandle import check_bind_device

            asyncio.create_task(check_bind_device(self))

    async def _route_message(self, message):
        """消息路由"""
        # Capture consent at ingress, before a bind wait or the ASR queue can delay the frame.
        pcm_session = consent.reply_for(self) if isinstance(message, bytes) else None
        # hello 先于绑定门禁放行
        scope = getattr(self, "scope", None)
        if scope and not scope.current():
            await self.websocket.close()
            return
        if not self.bind_completed_event.is_set() or self.need_bind:
            if isinstance(message, str) and message.lstrip().startswith("{"):
                try:
                    parsed = json.loads(message)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("type") == "hello":
                    await handleTextMessage(self, message)
                    return

        # 检查是否已经获取到真实的绑定状态
        if not self.bind_completed_event.is_set():
            # 还没有获取到真实状态，等待直到获取到真实状态或超时
            try:
                await asyncio.wait_for(self.bind_completed_event.wait(), timeout=1)
            except asyncio.TimeoutError:
                # 超时仍未获取到真实状态，丢弃消息
                await self._discard_message_with_bind_prompt()
                return

        # 已经获取到真实状态，检查是否需要绑定
        if self.need_bind:
            # 需要绑定，丢弃消息
            await self._discard_message_with_bind_prompt()
            return

        # 不需要绑定，继续处理消息

        if isinstance(message, str):
            await handleTextMessage(self, message)
        elif isinstance(message, bytes):
            # 处理来自MQTT网关的音频包
            if self.conn_from_mqtt_gateway and len(message) >= 16:
                handled = await self._process_mqtt_audio_message(message, pcm_session)
                if handled:
                    return

            # web 裸 PCM 上行（16k s16le），跳过 Opus 解码
            if self.audio_format == "pcm":
                self._enqueue_pcm_uplink(message, pcm_session)
                return

            # 入口处直接解码PCM，避免VAD和ASR重复解码
            pcm_frame = self._decode_opus_packet(message)
            if pcm_frame:
                self._enqueue_audio_frame(pcm_frame, pcm_session)

    def _enqueue_pcm_uplink(self, pcm_frame: bytes, pcm_session=None):
        """PCM 上行校验：裁掉奇数尾字节（只记一次日志），超长帧丢弃"""
        if not pcm_frame:
            return
        if len(pcm_frame) > 32000:  # 约 1s（16k s16le），超出视为异常流
            self.logger.bind(tag=TAG).warning(
                f"PCM 上行帧超限丢弃: {len(pcm_frame)}B"
            )
            return
        if len(pcm_frame) % 2:
            if not self._pcm_odd_logged:
                self._pcm_odd_logged = True
                self.logger.bind(tag=TAG).debug("PCM 上行奇数长度，裁掉尾字节")
            pcm_frame = pcm_frame[:-1]
            if not pcm_frame:
                return
        self._enqueue_audio_frame(pcm_frame, pcm_session)

    def _enqueue_audio_frame(self, pcm_frame: bytes, pcm_session=None):
        """未就绪时缓冲，只保留最近约 15 秒；就绪后直接交给消费线程。"""
        frame = consent.ConsentPCM(pcm_frame, pcm_session) if pcm_session is not None else pcm_frame
        if self._asr_ready:
            self.asr_audio_queue.put(frame)
            return
        with self._pending_audio_lock:
            while self._pending_audio_bytes + len(pcm_frame) > PENDING_AUDIO_MAX_BYTES:
                try:
                    dropped = self.asr_audio_queue.get_nowait()
                except queue.Empty:
                    break
                self._pending_audio_bytes = max(
                    0, self._pending_audio_bytes - (0 if isinstance(dropped, consent.Consent) else len(dropped))
                )
            self.asr_audio_queue.put(frame)
            self._pending_audio_bytes += len(pcm_frame)

    def _mark_asr_ready(self):
        """停止缓冲，暂存的帧交给消费线程。"""
        with self._pending_audio_lock:
            self._asr_ready = True
            self._pending_audio_bytes = 0

    def discard_queued_audio(self):
        """丢弃尚未消费的音频帧与待补 stop。"""
        with self._pending_audio_lock:
            while True:
                try:
                    self.asr_audio_queue.get_nowait()
                except queue.Empty:
                    break
            self._pending_audio_bytes = 0
        self._pending_voice_stop = False

    def mark_pending_voice_stop(self):
        """ASR 未就绪时记下 stop，就绪且缓冲排空后补一次识别。"""
        if self._pending_voice_stop:
            return
        self._pending_voice_stop = True
        self.logger.bind(tag=TAG).warning("ASR 未就绪，已暂存本次语音停止事件")

    def flush_pending_voice_stop(self):
        """缓冲排空后补做一次 stop。"""
        if consent.blocked(self) or not self._pending_voice_stop or self.asr is None:
            return
        if not self.asr_audio_queue.empty():
            return
        self._pending_voice_stop = False

        if self.asr.interface_type == InterfaceType.STREAM:
            asyncio.run_coroutine_threadsafe(self.asr._send_stop_request(), self.loop)
            return

        audio = voiceid.capture(self)
        self.reset_audio_states()
        if audio:
            asyncio.run_coroutine_threadsafe(
                self.asr.handle_voice_stop(self, audio), self.loop
            )

    async def finish_ota_listen(self, reply):
        if not reply.listening or consent.stale(self, consent.snapshot(self)) or consent.current(self) is not reply:
            return
        reply.listening = False
        self.client_voice_stop = True
        if self.asr.interface_type == InterfaceType.STREAM:
            await self.asr._send_stop_request()
        else:
            audio = consent.TurnFrames(self.asr_audio, consent.snapshot(self))
            self.reset_audio_states()
            if audio:
                await self.asr.handle_voice_stop(self, audio)
            else:
                await consent.finish(self, reply, None)

    async def _process_mqtt_audio_message(self, message, pcm_session=None):
        """
        处理来自MQTT网关的音频消息，解析16字节头部并提取音频数据，在入队前进行AEC处理

        Args:
            message: 包含头部的音频消息

        Returns:
            bool: 是否成功处理了消息
        """
        try:
            # 解析timestamp
            timestamp = int.from_bytes(message[8:12], "big")

            audio_data = message[16:]
            if self.audio_format == "pcm":
                # 裸 PCM 上行：AEC 后经校验入队
                if len(audio_data) % 2:
                    audio_data = audio_data[:-1]
                if timestamp > 0 and self.client_aec:
                    audio_data = self._apply_aec(timestamp, audio_data)
                self._enqueue_pcm_uplink(audio_data, pcm_session)
                return True
            pcm_frame = self._decode_opus_packet(audio_data)
            if not pcm_frame:
                return True

            # AEC处理：如果timestamp>0且启用了AEC
            if timestamp > 0 and self.client_aec:
                pcm_frame = self._apply_aec(timestamp, pcm_frame)

            self._enqueue_audio_frame(pcm_frame, pcm_session)
            return True
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"解析WebSocket音频包失败: {e}")

        # 处理失败，返回False表示需要继续处理
        return False

    def _apply_aec(self, timestamp: int, pcm_frame: bytes) -> bytes:
        """应用AEC处理 - 综合算法：互相关延迟估计 + Wiener滤波 + 频谱减法"""
        try:
            if not pcm_frame or len(pcm_frame) == 0:
                return pcm_frame

            if not hasattr(self, "aec_audio_cache") or not self.aec_audio_cache:
                return pcm_frame

            mic_audio = np.frombuffer(pcm_frame, dtype=np.int16).astype(np.float32)
            mic_rms = np.sqrt(np.mean(mic_audio ** 2))

            if mic_rms < 100:
                return pcm_frame

            sorted_timestamps = sorted(self.aec_audio_cache.keys())
            if len(sorted_timestamps) < 2:
                return pcm_frame

            # ========== 匹配参考帧（对数功率谱匹配） ==========
            n = len(mic_audio)

            # 找最接近的timestamp作为起点
            closest_idx = min(range(len(sorted_timestamps)), key=lambda i: abs(sorted_timestamps[i] - timestamp))

            # 预计算 mic_audio 的对数功率谱（循环内共用，避免重复FFT）
            mic_window = np.hanning(n)
            mic_fft = np.fft.rfft(mic_audio * mic_window)
            mic_psd = np.abs(mic_fft) ** 2
            mic_log_psd = 10 * np.log10(mic_psd + 1e-8)
            mic_P_xx = np.dot(mic_log_psd, mic_log_psd)

            # 用对数功率谱匹配找最佳帧：前后各找2帧
            best_corr = -1
            best_ref_idx = closest_idx
            best_ref_rms = 0.0

            for offset in range(-2, 3):  # T-2, T-1, T, T+1, T+2
                test_idx = closest_idx + offset
                if test_idx < 0 or test_idx >= len(sorted_timestamps):
                    continue
                test_ts = sorted_timestamps[test_idx]
                test_ref = np.frombuffer(self.aec_audio_cache[test_ts], dtype=np.int16).astype(np.float32)
                test_ref_rms = np.sqrt(np.mean(test_ref ** 2))
                if test_ref_rms < 50:
                    continue

                # 对数功率谱相关性
                test_window = np.hanning(len(test_ref))
                test_fft = np.fft.rfft(test_ref * test_window)
                test_psd = np.abs(test_fft) ** 2
                test_log_psd = 10 * np.log10(test_psd + 1e-8)
                P_xy = np.dot(mic_log_psd, test_log_psd)
                P_yy = np.dot(test_log_psd, test_log_psd)
                corr = abs(P_xy) / (np.sqrt(mic_P_xx) * np.sqrt(P_yy) + 1e-8)

                if corr > best_corr:
                    best_corr = corr
                    best_ref_idx = test_idx
                    best_ref_rms = test_ref_rms

            best_ts = sorted_timestamps[best_ref_idx]
            best_ref = np.frombuffer(self.aec_audio_cache[best_ts], dtype=np.int16).astype(np.float32)
            ref_rms = best_ref_rms

            if ref_rms < 50:
                return pcm_frame

            # 对齐参考信号（直接截取相同长度）
            aligned_ref = best_ref[:n]
            if len(aligned_ref) < n:
                aligned_ref = np.pad(aligned_ref, (0, n - len(aligned_ref)))

            # ========== 频域 AEC 处理（谱减法） ==========
            # 时域信号经过声学路径后相位失真，导致时域相关性低且P_xy正负不定
            # 频域幅度谱不受相位影响，对数功率谱相关性稳定在0.97+
            # 公式：result_mag = max(|mic_fft| - |ref_fft| * scale * coef, 0)

            mic_mag = np.abs(mic_fft)
            mic_phase = np.angle(mic_fft)
            ref_fft = np.fft.rfft(aligned_ref * np.hanning(n))
            ref_mag = np.abs(ref_fft)

            # 频域计算回声比例 scale
            scale = np.sum(mic_mag * ref_mag) / (np.dot(ref_mag, ref_mag) + 1e-8)

            # 自适应系数：根据scale和coh动态调整
            # scale大（回声强）-> coef大；coh高（匹配准）-> coef大
            raw_coef = 1.0 + scale * 3 + (best_corr - 0.97) * 30
            coef = max(0.5, min(3.0, raw_coef))

            # 谱减法（过减 + 半波整流）
            echo_mag = ref_mag * scale * coef
            result_mag = np.maximum(mic_mag - echo_mag * 1.5, mic_mag * 0.1)

            # 保留相位重建信号
            result_fft = result_mag * np.exp(1j * mic_phase)
            output = np.fft.irfft(result_fft, n)

            # 高置信度是纯回声时，再压一下确保VAD检测不到
            if best_corr >= 0.97 and ref_rms > 500:
                output = output * 0.3

            # 后处理：限幅
            output = np.clip(output, -32768, 32767)

            # 转换为bytes
            result = output.astype(np.int16).tobytes()

            return result

        except Exception as e:
            self.logger.bind(tag=TAG).warning(f"[AEC] 处理失败: {e}")
            return pcm_frame

    def _decode_opus_packet(self, opus_packet: bytes) -> bytes:
        """
        解码Opus数据包为PCM数据

        Args:
            opus_packet: Opus编码的音频数据

        Returns:
            bytes: 解码后的PCM数据，失败返回None
        """
        try:
            if not opus_packet or len(opus_packet) == 0:
                return None

            self._init_connection_state(self)
            pcm_frame = self._connection_opus_decoder.decode(opus_packet, 960)
            return pcm_frame
        except Exception as e:
            self.logger.bind(tag=TAG).debug(f"Opus解码失败: {e}")
            return None

    def _init_connection_state(self, conn):
        """为连接初始化独立的Opus解码器"""
        if not hasattr(conn, "_connection_opus_decoder"):
            conn._connection_opus_decoder = opuslib_next.Decoder(16000, 1)

    async def handle_restart(self, message):
        """处理服务器重启请求"""
        try:

            self.logger.bind(tag=TAG).info("收到服务器重启指令，准备执行...")

            # 发送确认响应
            await self.websocket.send(
                json.dumps(
                    {
                        "type": "server",
                        "status": "success",
                        "message": "服务器重启中...",
                        "content": {"action": "restart"},
                    }
                )
            )

            # 异步执行重启操作
            def restart_server():
                """实际执行重启的方法"""
                time.sleep(1)
                self.logger.bind(tag=TAG).info("执行服务器重启...")
                subprocess.Popen(
                    [sys.executable, "app.py"],
                    stdin=sys.stdin,
                    stdout=sys.stdout,
                    stderr=sys.stderr,
                    start_new_session=True,
                )
                os._exit(0)

            # 使用线程执行重启避免阻塞事件循环
            threading.Thread(target=restart_server, daemon=True).start()

        except Exception as e:
            self.logger.bind(tag=TAG).error(f"重启失败: {str(e)}")
            await self.websocket.send(
                json.dumps(
                    {
                        "type": "server",
                        "status": "error",
                        "message": f"Restart failed: {str(e)}",
                        "content": {"action": "restart"},
                    }
                )
            )

    def _initialize_components(self):
        try:
            if self.tts is None:
                self.tts = self._initialize_tts()
            # 打开语音合成通道
            asyncio.run_coroutine_threadsafe(
                self.tts.open_audio_channels(self), self.loop
            )
            if self.need_bind:
                self.bind_completed_event.set()
                return
            self.selected_module_str = build_module_string(
                self.config.get("selected_module", {})
            )
            self.logger = create_connection_logger(self.selected_module_str)

            """初始化组件"""
            if not isolated(self) and self.config.get("prompt") is not None:
                user_prompt = self.config["prompt"]
                # 使用快速提示词进行初始化
                prompt = self.prompt_manager.get_quick_prompt(user_prompt)
                self.change_system_prompt(prompt)
                self.logger.bind(tag=TAG).info(
                    f"快速初始化组件: prompt成功 {prompt[:50]}..."
                )

            """初始化本地组件"""
            if self.vad is None:
                self.vad = self._vad
            if self.asr is None:
                try:
                    self.asr = self._initialize_asr()
                except Exception as e:
                    # 配置错误同样按不可用降级
                    self.logger.bind(tag=TAG).error(f"ASR 初始化异常: {e}")
            if self.asr is None:
                self._asr_load_failed = True
                self.logger.bind(tag=TAG).error(
                    "ASR 未就绪，本次连接无法进行语音识别"
                )
                asyncio.run_coroutine_threadsafe(
                    self._notice_asr_unavailable(), self.loop
                )
            else:
                self._initialize_voiceprint()
                # 先起消费线程再放开缓冲
                asyncio.run_coroutine_threadsafe(
                    self.asr.open_audio_channels(self), self.loop
                )
                self._mark_asr_ready()

            """加载记忆"""
            self._initialize_memory()
            """加载意图识别"""
            self._initialize_intent()
            """初始化上报线程"""
            self._init_report_threads()
            """更新系统提示词"""
            if isolated(self):
                notes = turn_record.memories(self)
                if self.scope.policy.allows("server_plugin", "family_memory"):
                    from plugins_func.functions.family_memory import prompt_block
                    family = prompt_block(self.common_config, self.device_id, self.scope.household)
                    notes = "\n".join(filter(None, (family, notes)))
                if notes:
                    self.change_system_prompt(self.config["prompt"] + "\n" + notes)
                self.loop.call_soon_threadsafe(self.bind_completed_event.set)
                chess.restore(self)
                return
            self._init_prompt_enhancement()
            chess.restore(self)  # ai-robot
            """注入工具调用few-shot示例（仅function_call模式）"""
            self._inject_tool_call_fewshot()

        except Exception as e:
            if isolated(self):
                asyncio.run_coroutine_threadsafe(self.websocket.close(), self.loop)
            self.logger.bind(tag=TAG).error(f"实例化组件失败: {e}")

    async def _notice_asr_unavailable(self):
        """只下发文本，不带 tts start/stop：固件回 Idle 时会清屏。"""
        try:
            await send_tts_message(self, "sentence_start", ASR_UNAVAILABLE_NOTICE)
        except Exception as e:
            self.logger.bind(tag=TAG).warning(f"下发 ASR 不可用提示失败: {e}")

    def _init_prompt_enhancement(self):

        # 更新上下文信息
        self.prompt_manager.update_context_info(self, self.client_ip)
        # ai-robot: the household's people (family_memory) go into the <family> block of the template.
        try:
            from plugins_func.functions.family_memory import prompt_block

            home = (self.voice_household or "") if voiceid.enabled(self) else None
            family = prompt_block(self.common_config, self.headers.get("device-id"), home)
        except Exception as e:
            self.logger.bind(tag=TAG).warning(f"family block skipped: {type(e).__name__}")
            family = None
        func_handler = getattr(self, "func_handler", None)
        enhanced_prompt = self.prompt_manager.build_enhanced_prompt(
            self.config["prompt"],
            self.device_id,
            self.client_ip,
            emoji_enabled=(self.features or {}).get("emoji", True),
            tts_voice_enabled=bool(func_handler and func_handler.server_plugin_executor.has_tool("tts_voice")),
            family=family,
            voice_active=voiceid.enabled(self),
            memories=turn_record.memories(self),  # ai-robot: household digest
        )
        if enhanced_prompt:
            self.change_system_prompt(enhanced_prompt)
            self.logger.bind(tag=TAG).debug("系统提示词已增强更新")

    def _inject_tool_call_fewshot(self):
        """注入工具调用 few-shot 示例到对话历史。
        结构：正样本（工具调用示例）放在动态 system 之前，可命中前缀缓存；
        负样本（直接回答示例）放在动态 system 之后、紧挨真实用户消息，
        确保模型在处理用户消息前最后看到的是"不调工具"的行为模式。
        """
        if self.intent_type != "function_call":
            return
        if not hasattr(self, "func_handler") or self.func_handler is None:
            return

        tools = self.func_handler.get_functions()
        if not tools:
            return

        tool_names = {t.get("function", {}).get("name") for t in tools}

        # Examples in the robot's language. Nobody said them (is_temporary), but the model remembers what is in them: a hedgehog in an example turned up
        # in the talk with a sad child. So they hold nothing to talk about, and no goodbye, or a newcomer hears "de jó, hogy újra itt vagy".
        # Asked for the first question of the talk, the robot named the one of the example: so each says itself that it is none.
        NOT_SAID = "Only an example of a tool call: nobody asked or said this. The talk begins after the examples."

        def example(number, said, name, arguments, result):
            call_id = f"fewshot_{number}"
            call = dict(id=call_id, type="function", index=0, function=dict(name=name, arguments=json.dumps(arguments, ensure_ascii=False)))
            for message in (Message(role="user", content=said), Message(role="assistant", tool_calls=[call]),
                            Message(role="tool", tool_call_id=call_id, content=result)):
                message.is_temporary = True
                self.dialogue.put(message)

        eyes = "🙂 " if (self.features or {}).get("emoji", True) else ""
        example(1, "Mennyi kettő meg három?", "direct_answer", {"response": f"{eyes}Öt."}, NOT_SAID)
        if "handle_exit_intent" in tool_names:
            example(2, "Most ne figyelj!", "handle_exit_intent", {"say_goodbye": "Rendben, pihenek."}, NOT_SAID)

        self.logger.bind(tag=TAG).debug("已注入工具调用 few-shot 示例")

    def _init_report_threads(self):
        """初始化ASR和TTS上报线程"""
        if not self.read_config_from_api or self.need_bind:
            return
        if self.chat_history_conf == 0:
            return
        if self.report_thread is None or not self.report_thread.is_alive():
            self.report_thread = threading.Thread(
                target=self._report_worker, daemon=True
            )
            self.report_thread.start()
            self.logger.bind(tag=TAG).info("TTS上报线程已启动")

    def _initialize_tts(self):
        """初始化TTS"""
        tts = None
        if not self.need_bind:
            tts = initialize_tts(self.config)

        if tts is None:
            if isolated(self):
                raise ValueError("Missing scoped TTS")
            tts = DefaultTTS(self.config, delete_audio_file=True)

        return tts

    def _initialize_asr(self):
        """初始化ASR"""
        if (
                self._asr is not None
                and hasattr(self._asr, "interface_type")
                and self._asr.interface_type == InterfaceType.LOCAL
        ):
            # 如果公共ASR是本地服务，则直接返回
            # 因为本地一个实例ASR，可以被多个连接共享
            asr = self._asr
        else:
            # 如果公共ASR是远程服务，则初始化一个新实例
            # 因为远程ASR，涉及到websocket连接和接收线程，需要每个连接一个实例
            asr = initialize_asr(self.config)

        # ai-robot: count ASR seconds / enforce limits on per-connection (remote) ASR instances
        if households.enabled(self.common_config) and asr is not self._asr and asr is not None:
            asr = households.meter_asr(asr, self.common_config, self.headers.get("device-id"),
                                       self.logger.bind(tag=TAG))
        return asr

    def _initialize_voiceprint(self):
        """为当前连接初始化声纹识别"""
        try:
            voiceprint_config = self.config.get("voiceprint", {})
            if voiceprint_config:
                voiceprint_provider = VoiceprintProvider(voiceprint_config)
                if voiceprint_provider is not None and voiceprint_provider.enabled:
                    self.voiceprint_provider = voiceprint_provider
                    self.logger.bind(tag=TAG).info("声纹识别功能已在连接时动态启用")
                else:
                    self.logger.bind(tag=TAG).debug("声纹识别功能启用但配置不完整")
            else:
                self.logger.bind(tag=TAG).info("声纹识别功能未启用")
        except Exception as e:
            self.logger.bind(tag=TAG).warning(f"声纹识别初始化失败: {str(e)}")

    async def _background_initialize(self):
        """在后台初始化配置和组件（完全不阻塞主循环）"""
        try:
            # 异步获取差异化配置
            if not isolated(self):
                await self._initialize_private_config_async()
            selected = self.config["selected_module"]
            if isolated(self):
                self.scope.scratch.mkdir(parents=True, exist_ok=True)
            modules = await self.loop.run_in_executor(
                self.executor, initialize_modules, self.logger, self.config,
                False, False, isolated(self), False,
                self.memory is None and "Memory" in selected,
                self.intent is None and "Intent" in selected,
                False,  # Startup already announced the legacy intent and memory providers.
            )
            self.memory = modules.get("memory", self.memory)
            self.intent = modules.get("intent", self.intent)
            if isolated(self):
                self.llm = modules["llm"]
                harden_llm_client(self.llm, selected_llm_config(self.config))
                self._ai_robot_meter_llm()
            # 在线程池中初始化组件
            self.executor.submit(self._initialize_components)
        except Exception as e:
            if isolated(self):
                await self.websocket.close()
            self.logger.bind(tag=TAG).error(f"后台初始化失败: {e}")

    async def _initialize_private_config_async(self):
        """从接口异步获取差异化配置（异步版本，不阻塞主循环）"""
        if not self.read_config_from_api:
            # ai-robot: local per-device profile (households.yaml) instead of the manager-api
            self.need_bind = False
            self.bind_completed_event.set()
            try:
                private_config = households.private_config(
                    self.common_config, self.headers.get("device-id")
                )
            except Exception as e:
                self.logger.bind(tag=TAG).error(f"ai-robot profile error: {e}")
                private_config = {}
            if not private_config:
                self._ai_robot_meter_llm()
                return
            self.logger.bind(tag=TAG).info(
                f"ai-robot profile for {redact(self.headers.get('device-id'))}: "
                f"{redact(private_config['selected_module'])}"
            )
        else:
            try:
                begin_time = time.time()
                private_config = await get_private_config_from_api(
                    self.config,
                    self.headers.get("device-id"),
                    self.headers.get("client-id", self.headers.get("device-id")),
                )
                private_config["delete_audio"] = bool(self.config.get("delete_audio", True))
                private_config["tts_timeout"] = self.config.get("tts_timeout", 15)
                self.logger.bind(tag=TAG).info(
                    f"{time.time() - begin_time} 秒，异步获取差异化配置成功"
                )
                self.need_bind = False
                self.bind_completed_event.set()
            except DeviceNotFoundException as e:
                self.need_bind = True
                private_config = {}
            except DeviceBindException as e:
                self.need_bind = True
                self.bind_code = e.bind_code
                private_config = {}
            except Exception as e:
                self.need_bind = True
                self.logger.bind(tag=TAG).error(f"异步获取差异化配置失败: {e}")
                private_config = {}

        init_llm, init_tts, init_memory, init_intent = (
            False,
            False,
            False,
            False,
        )

        init_vad = check_vad_update(self.common_config, private_config)
        init_asr = check_asr_update(self.common_config, private_config)

        if init_vad:
            self.config["VAD"] = private_config["VAD"]
            self.config["selected_module"]["VAD"] = private_config["selected_module"][
                "VAD"
            ]
        if init_asr:
            self.config["ASR"] = private_config["ASR"]
            self.config["selected_module"]["ASR"] = private_config["selected_module"][
                "ASR"
            ]
        if private_config.get("TTS", None) is not None:
            init_tts = True
            self.config["TTS"] = private_config["TTS"]
            self.config["selected_module"]["TTS"] = private_config["selected_module"][
                "TTS"
            ]
        if private_config.get("LLM", None) is not None:
            init_llm = True
            self.config["LLM"] = private_config["LLM"]
            self.config["selected_module"]["LLM"] = private_config["selected_module"][
                "LLM"
            ]
        if private_config.get("VLLM", None) is not None:
            self.config["VLLM"] = private_config["VLLM"]
            self.config["selected_module"]["VLLM"] = private_config["selected_module"][
                "VLLM"
            ]
        if private_config.get("Memory", None) is not None:
            init_memory = True
            self.config["Memory"] = private_config["Memory"]
            self.config["selected_module"]["Memory"] = private_config[
                "selected_module"
            ]["Memory"]
        if private_config.get("Intent", None) is not None:
            init_intent = True
            self.config["Intent"] = private_config["Intent"]
            model_intent = private_config.get("selected_module", {}).get("Intent", {})
            self.config["selected_module"]["Intent"] = model_intent
            # 加载插件配置
            if model_intent != "Intent_nointent":
                plugin_from_server = private_config.get("plugins", {})
                for plugin, config_str in plugin_from_server.items():
                    plugin_from_server[plugin] = json.loads(config_str)
                # 将模块级别的插件配置复制到各具体函数名，
                # 方便后续 per-function 查找描述、news_sources 等配置
                for module_name, func_names in module_func_map.items():
                    if module_name in plugin_from_server:
                        module_config = plugin_from_server[module_name]
                        for func_name in func_names:
                            if func_name not in plugin_from_server:
                                plugin_from_server[func_name] = module_config
                self.config["plugins"] = plugin_from_server
                # 将模块级别的插件名展开为具体函数名
                expanded_functions = []
                for plugin_key in plugin_from_server.keys():
                    if plugin_key in all_function_registry:
                        expanded_functions.append(plugin_key)
                    elif plugin_key in module_func_map:
                        expanded_functions.extend(module_func_map[plugin_key])
                    else:
                        expanded_functions.append(plugin_key)
                self.config["Intent"][self.config["selected_module"]["Intent"]][
                    "functions"
                ] = expanded_functions
        if private_config.get("prompt", None) is not None:
            self.config["prompt"] = private_config["prompt"]
        # 获取声纹信息
        if private_config.get("voiceprint", None) is not None:
            self.config["voiceprint"] = private_config["voiceprint"]
        if private_config.get("summaryMemory", None) is not None:
            self.config["summaryMemory"] = private_config["summaryMemory"]
        if private_config.get("device_max_output_size", None) is not None:
            self.max_output_size = int(private_config["device_max_output_size"])
        if private_config.get("chat_history_conf", None) is not None:
            self.chat_history_conf = int(private_config["chat_history_conf"])
        # 旧管理端成功响应缺字段表示不增加限制；已知读取失败不能当作空策略。
        self.config["mcp_server_disabled_tools"] = (
            None if self.need_bind else private_config.get("mcp_server_disabled_tools", {})
        )
        if private_config.get("mcp_endpoint", None) is not None:
            self.config["mcp_endpoint"] = private_config["mcp_endpoint"]
        if private_config.get("mcp_endpoint_disabled_tools", None) is not None:
            self.config["mcp_endpoint_disabled_tools"] = private_config[
                "mcp_endpoint_disabled_tools"
            ]
        if private_config.get("mcp_forward_speaker", None) is not None:
            self.config["mcp_forward_speaker"] = private_config["mcp_forward_speaker"]
        if private_config.get("context_providers", None) is not None:
            self.config["context_providers"] = private_config["context_providers"]

        # 注入替换词到 TTS 模块配置
        if private_config.get("correct_words", None) is not None:
            select_tts_module = self.config["selected_module"]["TTS"]
            self.config["TTS"][select_tts_module]["correct_words"] = private_config[
                "correct_words"
            ]

        # 用连接自己的池；默认池留给 to_thread 的推理
        if self.executor is None:  # close() 已释放
            return
        try:
            modules = await self.loop.run_in_executor(
                self.executor,
                initialize_modules,
                self.logger,
                private_config,
                init_vad,
                init_asr,
                init_llm,
                init_tts,
                init_memory,
                init_intent,
            )
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"初始化组件失败: {e}")
            modules = {}
        if modules.get("tts", None) is not None:
            self.tts = modules["tts"]
        if modules.get("vad", None) is not None:
            self.vad = modules["vad"]
        if modules.get("asr", None) is not None:
            self.asr = modules["asr"]
        if modules.get("llm", None) is not None:
            harden_llm_client(modules["llm"], selected_llm_config(private_config))
            self.llm = modules["llm"]
        if modules.get("intent", None) is not None:
            self.intent = modules["intent"]
        if modules.get("memory", None) is not None:
            self.memory = modules["memory"]
        self._ai_robot_meter_llm()  # ai-robot

    def _ai_robot_meter_llm(self):
        """ai-robot: wrap this connection's LLM in a per-device usage meter / limit (core/households.py)."""
        if households.enabled(self.common_config) and not isinstance(self.llm, households.MeteredLLM) \
                and self.llm is not None:
            text = self.common_config.get("server", {}).get("auth", {}).get(
                "limit_text", "Bocsi, mára elfogyott a beszélgetős keretem. Holnap folytassuk!")
            self.llm = households.MeteredLLM(self.llm, self.common_config, self.headers.get("device-id"),
                                             self.logger.bind(tag=TAG), text, self.scope)

    def _initialize_memory(self):
        if self.memory is None:
            return
        """初始化记忆模块"""
        self.memory.init_memory(
            role_id=self.device_id,
            llm=self.llm,
            summary_memory=self.config.get("summaryMemory", None),
            save_to_file=not self.read_config_from_api,
        )

        # 获取记忆总结配置
        memory_config = self.config["Memory"]
        memory_type = self.config["Memory"][self.config["selected_module"]["Memory"]][
            "type"
        ]
        # 如果使用 nomen 或 mem_report_only，直接返回
        if memory_type == "nomem" or memory_type == "mem_report_only":
            return
        # 使用 mem_local_short 模式
        elif memory_type == "mem_local_short":
            memory_llm_name = memory_config[self.config["selected_module"]["Memory"]][
                "llm"
            ]
            if memory_llm_name and memory_llm_name in self.config["LLM"]:
                # 如果配置了专用LLM，则创建独立的LLM实例
                from core.utils import llm as llm_utils

                memory_llm_config = llm_select.effective(self.config, memory_llm_name)
                memory_llm_type = memory_llm_config.get("type", memory_llm_name)
                memory_llm = llm_utils.create_instance(
                    memory_llm_type, memory_llm_config
                )
                harden_llm_client(memory_llm, memory_llm_config)
                self.logger.bind(tag=TAG).info(
                    f"为记忆总结创建了专用LLM: {memory_llm_name}, 类型: {memory_llm_type}"
                )
                self.memory.set_llm(memory_llm)
            else:
                # 否则使用主LLM
                self.memory.set_llm(self.llm)
                self.logger.bind(tag=TAG).info("使用主LLM作为意图识别模型")

    def _initialize_intent(self):
        if self.intent is None:
            return
        self.intent_type = self.config["Intent"][
            self.config["selected_module"]["Intent"]
        ]["type"]
        if self.intent_type == "function_call" or self.intent_type == "intent_llm":
            self.load_function_plugin = True
        """初始化意图识别模块"""
        # 获取意图识别配置
        intent_config = self.config["Intent"]
        intent_type = self.config["Intent"][self.config["selected_module"]["Intent"]][
            "type"
        ]

        # 如果使用 nointent，直接返回
        if intent_type == "nointent":
            return
        # 使用 intent_llm 模式
        elif intent_type == "intent_llm":
            intent_llm_name = intent_config[self.config["selected_module"]["Intent"]][
                "llm"
            ]

            if intent_llm_name and intent_llm_name in self.config["LLM"]:
                # 如果配置了专用LLM，则创建独立的LLM实例
                from core.utils import llm as llm_utils

                intent_llm_config = llm_select.effective(self.config, intent_llm_name)
                intent_llm_type = intent_llm_config.get("type", intent_llm_name)
                intent_llm = llm_utils.create_instance(
                    intent_llm_type, intent_llm_config
                )
                harden_llm_client(intent_llm, intent_llm_config)
                self.logger.bind(tag=TAG).info(
                    f"为意图识别创建了专用LLM: {intent_llm_name}, 类型: {intent_llm_type}"
                )
                self.intent.set_llm(intent_llm)
            else:
                # 否则使用主LLM
                self.intent.set_llm(self.llm)
                self.logger.bind(tag=TAG).info("使用主LLM作为意图识别模型")

        """加载统一工具处理器"""
        self.func_handler = UnifiedToolHandler(self)

        # 异步初始化工具处理器
        if hasattr(self, "loop") and self.loop:
            asyncio.run_coroutine_threadsafe(self.func_handler._initialize(), self.loop)

    def change_system_prompt(self, prompt):
        self.prompt = prompt
        # 更新系统prompt至上下文
        self.dialogue.update_system_message(self.prompt)

    def _turn_cancelled(self, current_sentence_id):
        return self.client_abort or current_sentence_id != self.sentence_id

    def opening_heard(self, sid):
        """False while only a filler or the model's preamble was sent, but not yet the mode it started or the result of a move."""
        if thinking_filler.only(self, sid):
            return False
        opening = getattr(self, "_mode_opening", None)
        return not opening or opening[0] != sid or spoken_history.began(self, *opening)

    def _finish_riddle_start(self, sid, *, heard):
        with self._turn_lock:
            if sid != self.sentence_id or heard and not self.opening_heard(sid):
                return
            activate, self._pending_riddle = self._pending_riddle, None
            if heard and activate:
                activate()

    def _reply_humor(self, move, sid, query, speaker, plan=None, *, inside=False):
        """inside: the model started the mode, so the turn is open already and its owner closes it."""
        joke = move.action == "tell_joke"
        plan = plan or kids_modes.Plan(move)
        # The model tells the story afterwards, so it must see what was asked for.
        in_dialogue = joke or plan.asks_story
        previous = self.active_riddle
        if not in_dialogue:
            # Keep riddles out of model prompts, including the memory digest.
            turn_record.flag(self, sid, "riddle")
        if not inside:
            turn_timing.begin_reply(self, sid)
        text, commit, failed = move.text, None, False
        try:
            if move.action in humor.HUMOR_TOOLS:
                if not allowed(self, "server_plugin", move.action):
                    return True
                starter = tell_joke if joke else get_riddle
                level = {} if joke or not plan.listener else {"_band": plan.listener.band, "topic": plan.topic}
                reply = starter(self, _speaker=speaker, **level)
                text, commit = reply.response, reply.commit

            elif move.action == "quiz":
                band, hard = (plan.listener.band, plan.listener.hard) if plan.listener else (self.kids_quiz_band, self.kids_quiz_hard)
                started = next((game for game in (getattr(plan.answered, "game", None), plan.score, previous, kids_state.left(self)) if isinstance(game, kids_quiz.Quiz)), None)
                changed = plan.group == kids_group.ALONE or not (plan.answered or plan.score) and plan.listener and kids_listener.changes(self, plan.listener)  # Somebody new begins with a score of their own.
                text, commit = kids_quiz.start(self, band, None if changed else started, hard=hard)
                self.kids_quiz_band, self.kids_quiz_hard = band, hard

            elif move.action == "game":
                move, commit = kids_games.start(self, move.game, kids_boards.connected(self))
                text = move.text
        except Exception as exc:
            if inside:
                raise  # chat() ends the turn of the model.
            # Unsaid, this would end with the worker, and the child would hear nothing.
            self.logger.bind(tag=TAG).warning(f"Mode not started ({error_place(exc)})")
            text, commit, move, failed = kids_entry.FAILED, None, humor.RiddleMove(move.action), True

        viewer = not joke and kids_boards.connected(self)
        text, made = (text, None) if joke else board_offer.reply(self, sid, move, commit, text, viewer, before=previous)
        if commit and plan.note:
            text = f"{plan.note} {text}"
        text = voiceid.output(self, f"{plan.lead} {text}" if plan.lead else text)
        item = commit.item if commit and not joke else None
        ops = kids_boards.riddle_step(previous, move, item) if not joke and kids_boards.attached(self) else None
        ops = kids_group.titled(self, plan, ops) or kids_boards.unask(self)
        # Publish state and the entire playback turn under one ownership check.
        with self._turn_lock:
            if self._humor_closed or self._humor_cancelled or self._turn_cancelled(sid):
                return True
            self.story_active = False
            self.told_own_name = getattr(self, "told_own_name", False) or variety.introduces(text)
            kids_modes.settle(self, plan)
            board_offer.arm(self, made, shown=bool(ops))
            if not plan.routine and not failed:
                self.kids_left = None
            # "Rendben, két perc." is a segment of its own and confirms the timer. Other modes begin with a question, and
            # their short first sentence ("Jó, játsszunk!") may be the model's own preamble.
            timer = plan.routine is not None and plan.routine.note == "timer"
            self._mode_opening = (sid, text.split(".")[0] if timer else text) if inside else None
            if ops:
                self._pending_board = (sid, ops)  # Shown with the first audio packet.
            speech = kids_languages.speech(move.game)
            self.foreign_speech = (sid, *speech) if speech else None
            self.tts.store_tts_text(sid, text)
            if commit and not joke:
                # Arm before publishing to TTS. A caption alone cannot start a game.
                stays = plan.group is not None and plan.group.ready and kids_state.open_game(self)  # Cut off before its first sound, the reply changes nothing.
                self.active_riddle, self.last_humor = self.active_riddle if stays else None, None
                self._pending_riddle = commit.activate
            if not inside:
                self.tts.tts_text_queue.put(TTSMessageDTO(
                    sentence_id=sid, sentence_type=SentenceType.FIRST, content_type=ContentType.ACTION))
            self.tts.tts_one_sentence(self, ContentType.TEXT, content_detail=text, sentence_id=sid)
            if not inside:
                self.tts.tts_text_queue.put(TTSMessageDTO(
                    sentence_id=sid, sentence_type=SentenceType.LAST, content_type=ContentType.ACTION))
            if commit and joke:
                commit.activate()
                self._humor_starter = True
            elif plan.routine:  # A timer leaves an open riddle or game alone.
                if plan.routine.apply:
                    self._pending_riddle = plan.routine.apply
                    self._pending_board = (sid, plan.routine.scene) if plan.routine.scene and kids_boards.attached(self) else None
            elif failed:  # Nothing began: an open game stays as it was, on the board, too.
                self._pending_riddle = None
            elif not commit:
                offer = replace(move.game, last_move=time.monotonic()) if move.game else None
                goes_on = not inside or type(offer) is type(kids_state.open_game(self))  # A move the model passed on.
                self.active_riddle = offer if goes_on else None
                if offer and not goes_on:  # The offer may still wait behind a filler.
                    self._pending_riddle = lambda: setattr(self, "active_riddle", offer)
                self.last_humor = "get_riddle" if move.text and not plan.question and not move.action.startswith(("quiz", "game")) else None
                self._pending_riddle = board_offer.when_heard(self, move, self._pending_riddle)
            self._pending_riddle = kids_modes.when_heard(self, plan, self._pending_riddle)
            if in_dialogue:
                if not inside:
                    self.dialogue.put(Message(role="user", content=voiceid.user_message(self, query, speaker)))
                self.dialogue.put(Message(role="assistant", content=text))
                self._playback_only_sid = None
                spoken_history.after_put(self, sid)

        # The device history lock and disk I/O must never delay abort, wake or close.
        try:
            if commit:
                commit.remember()
            if not joke:
                if not failed:
                    kids_modes.note_riddle(self, sid, plan, move, item or (previous.item if previous else None))
                kids_modes.finish(self, plan)
        except Exception as exc:  # The reply is on its way already.
            self.logger.bind(tag=TAG).warning(f"Game not recorded ({type(exc).__name__})")
        return True

    def _reply_chess(self, step, sid, query="", *, inside=False):
        """The server's reply in a game of chess. The change of the game and its speech are published together, or neither.
        inside: a tool of the model asked for it, so the turn is open already and its owner closes it."""
        turn_record.flag(self, sid, "riddle")  # Not for the memory digest.
        if not inside:
            turn_timing.begin_reply(self, sid)
        with self._turn_lock:
            if self._humor_closed or self._humor_cancelled or self._turn_cancelled(sid):
                return True
            if not chess.commit(self, step):
                step = chess.changed(self)
            text = voiceid.output(self, step.text)
            if step.begins:
                board_offer.unask(self)
            if step.begins or step.waits:
                if getattr(self, "lesson", None):
                    lesson.leave(self)
                self.story_active, self.last_humor = False, None
                self.kids_question = self.kids_left = self.kids_group = None
            if step.after is not None:
                self._pending_board = None
            self.kids_confirm = self.foreign_speech = None
            self._mode_opening = (sid, text) if inside else None
            self._pending_riddle = chess.when_heard(self, step)
            self.tts.store_tts_text(sid, text)
            if not inside:
                self._playback_only_sid = sid
                self.tts.tts_text_queue.put(TTSMessageDTO(sentence_id=sid, sentence_type=SentenceType.FIRST, content_type=ContentType.ACTION))
            self.tts.tts_one_sentence(self, ContentType.TEXT, content_detail=text, sentence_id=sid)
        more = ""
        try:  # The robot is speaking already.
            chess_board.moved(self, step)
            if step.after is not None:
                chess.save(self)
            if step.begins or step.after is not None and step.after.state == chess.OVER and step.before is not step.after:
                turn_record.kids(self, sid, dict(mode="game", item=chess.KIND, move=chess.recorded(step)))
            if step.reviews:
                more = chess.ending(self, step)
            elif step.teaches:
                more = chess.taught(self, step)
            elif step.remark:
                if chess.may_remark(self, step):
                    kind = chess.judged(self, step) if step.after.mode == chess.NORMAL else ""
                    more = self._chess_remark(step, kind, query, sid) if chess.remarkable(self, step, kind) else ""
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"Chess: nothing added to the move ({type(exc).__name__})")
        with self._turn_lock:
            if self._humor_closed or self._humor_cancelled or self._turn_cancelled(sid):
                return True
            if more := voiceid.output(self, more):
                if step.remark:
                    chess.remarked(self, step, more)
                self.tts.store_tts_text(sid, f"{text} {more}")
                self.tts.tts_one_sentence(self, ContentType.TEXT, content_detail=more, sentence_id=sid)
            if not inside:
                self.tts.tts_text_queue.put(TTSMessageDTO(sentence_id=sid, sentence_type=SentenceType.LAST, content_type=ContentType.ACTION))
        if (step.remark or step.teaches) and (getattr(self, "chess_judged", None) or ((),))[0] != step.after.moves:
            chess.judged(self, step)  # For the talk about the game. The child does not wait for it.
        return True

    def _chess_remark(self, step, kind, query, sid):
        """A sentence of the model beside the robot's move, or "" when it is late, fails, calls a tool or says too much."""
        self.chess_note = (sid, chess.note(self, step, kind))
        history = copy.copy(self.dialogue)
        history.dialogue = [*self.dialogue.dialogue, Message(role="user", content=humor._transcript(query) or "(lépés)")]
        functions = llm_request.tools(self, sid)
        messages, _ = llm_request.messages(self, history, sid, functions, "" if self.memory is not None else None)
        turn_record.asked(self, sid, messages, functions)
        over = threading.Event()

        def ask():
            mark = llm_select.marked(self.llm, "chess")
            answers = self.llm.response_with_functions(self.session_id, messages, functions=functions, **mark) if functions is not None else self.llm.response(self.session_id, messages, **mark)
            said = ""
            try:
                for part in answers:
                    content, calls = (part, None) if functions is None else (part["content"], None) if "content" in part else part
                    if calls or over.is_set() or self._turn_cancelled(sid):
                        return ""
                    said += content or ""
            finally:
                if close := getattr(answers, "close", None):
                    close()
            return said

        try:
            return chess.fitting(self.executor.submit(ask).result(chess.REMARK_SECONDS), self, step)
        except FutureTimeoutError:
            return ""
        finally:
            over.set()

    def _take_move(self, move, sid, plan):
        """The move counts, and the model speaks its result together with an answer to what else was said. False: the turn is no longer ours."""
        previous, viewer = self.active_riddle, kids_boards.connected(self)
        ops = kids_group.titled(self, plan, kids_boards.riddle_step(previous, move)) if kids_boards.attached(self) else None
        _, made = board_offer.reply(self, sid, move, None, move.text, viewer, before=previous, by_model=True)
        with self._turn_lock:
            if self._humor_closed or self._humor_cancelled or self._turn_cancelled(sid):
                return False
            kids_modes.settle(self, plan)  # First: somebody new starts a score of their own, and this move already counts in it.
            board_offer.arm(self, made, shown=bool(ops))
            now = time.monotonic()
            self.active_riddle = replace(move.game, last_move=now, talked=not kids_state.finished(replace(move.game, last_move=now))) if move.game else None
            self.last_humor = "get_riddle" if not move.action.startswith(("quiz", "game")) else None
            self.kids_left, self.kids_judged, self._refused_move = None, (sid, move.text), sid
            speech = kids_languages.speech(move.game)
            self.foreign_speech = (sid, *speech) if speech else None
            if plan.group is not None:  # The turn passes at once, like the move itself, whatever is heard of the reply.
                kids_group.when_heard(self, plan, self._pending_riddle)()
                self._pending_riddle = None
            self._judged_begun, self._judged_preamble = None, self.tts.get_tts_text(sid)  # "Nézzük!" beside a passed-on move is not the result.
            if ops:
                self._pending_board = (sid, ops)
        try:
            kids_modes.note_riddle(self, sid, plan, move, previous.item if previous else None)
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"Game not recorded ({type(exc).__name__})")
        return True

    def _delete_drawing(self, query, speaker, sid):
        """A clear yes to the server's question about a kept drawing is carried out without the model. False: the turn goes on as usual.
        It comes before the games, the lesson and the story, and leaves them as they are."""
        from plugins_func.functions import board_keep

        content = voiceid.user_message(self, query, speaker)
        if not board_keep.agreed(self, content):
            return False
        story = self.drawing_to_delete.story
        self.turn_count += 1
        turn_timing.begin_reply(self, sid)
        self.dialogue.put(Message(role="user", content=content))
        call = asyncio.run_coroutine_threadsafe(
            self.func_handler.tool_manager.execute_tool(board.KEEP, {"action": "delete"}, speaker=speaker), self.loop)
        try:
            result = call.result(int(self.config.get("tool_call_timeout", 30)))
        except Exception as exc:
            call.cancel()
            self.logger.bind(tag=TAG).warning(f"Drawing not deleted ({type(exc).__name__})")
            result = None
        text = board_keep.outcome(result)
        with self._turn_lock:
            if self._humor_closed or self._turn_cancelled(sid):
                return True
            self.story_active = story  # The words of the yes sounded like the end of a tale.
            self.tts.store_tts_text(sid, text)
            self.tts.tts_text_queue.put(TTSMessageDTO(sentence_id=sid, sentence_type=SentenceType.FIRST, content_type=ContentType.ACTION))
            self.tts.tts_one_sentence(self, ContentType.TEXT, content_detail=text, sentence_id=sid)
            self.tts.tts_text_queue.put(TTSMessageDTO(sentence_id=sid, sentence_type=SentenceType.LAST, content_type=ContentType.ACTION))
            self.dialogue.put(Message(role="assistant", content=text))
            spoken_history.after_put(self, sid)
        return True

    def _say_judged(self, sid):
        """The server's own reply to a judged move when the model failed or ended before it said a word. False: there is none, or something was said."""
        judged, text = getattr(self, "kids_judged", None) or (None, "")
        if judged != sid or not text or getattr(self, "_judged_begun", None) == sid \
                or self.tts.get_tts_text(sid) != getattr(self, "_judged_preamble", None):
            return False
        self.tts.tts_text_queue.put(
            TTSMessageDTO(sentence_id=sid, sentence_type=SentenceType.MIDDLE, content_type=ContentType.TEXT, content_detail=text))
        self.tts.store_tts_text(sid, text)
        self.dialogue.put(Message(role="assistant", content=text))
        spoken_history.after_put(self, sid)
        return True

    def _prepare_mode(self, wanted, sid, speaker):
        """(plan, what the model is told) for a start_mode call. A plan to speak ends the turn without the model;
        without one the model goes on: it teaches, tells the tale, or says that the mode is not available."""
        message = next((m for m in reversed(self.dialogue.dialogue) if m.role == "user"), None)
        text = humor._transcript(message.content) if message else ""
        try:
            if isinstance(wanted := chess.instead(self, wanted), chess.Wish):
                return chess.asked(self, wanted, text, sid)
            if kids_entry.as_lesson(self, wanted, text, speaker):
                right = kids_entry.right_beside(self, text) if wanted.answer else None
                open_lesson = getattr(self, "lesson", None)
                if open_lesson and open_lesson.teaching and not open_lesson.ending and not self.story_active \
                        and not kids_state.open_game(self):  # chat() has counted this turn already.
                    return None, f"Learning mode is on already.{kids_entry.about(wanted.topic)} Go on with the <lesson> rules."
                with self._turn_lock:
                    if self._turn_cancelled(sid):
                        return None, kids_entry.UNAVAILABLE
                    self.story_active = False  # A tale would keep the lesson away.
                for said in (text, ""):  # "Ne mesét, inkább tanulni!" would refuse the lesson; the model has understood it.
                    turn = lesson.on_user_turn(self, kids_entry.lesson_request(wanted, said), speaker, sid)
                    if turn and turn.current:
                        break
                else:
                    return None, "No learning mode now. Teach it yourself in small steps, with one question at a time."
                with self._turn_lock:
                    if not lesson.commit(self, turn, sid, message):
                        return None, kids_entry.UNAVAILABLE
                    self.active_riddle = self.last_humor = None
                    self.kids_confirm = (sid, right) if right else None
                    board_offer.unask(self)
                lesson.save_notes(self, turn)
                lesson.record(self, sid)
                return None, "Learning mode is on. Follow the <lesson> rules and begin now."
            if asks := kids_entry.over_the_head(self, wanted, text):
                return None, asks
            plan = kids_entry.plan(self, wanted, text, speaker)
            if plan and plan.move.action == "ordinary":  # A tale, told by the model.
                with self._turn_lock:
                    if self._turn_cancelled(sid):
                        return None, kids_entry.UNAVAILABLE
                    kids_entry.begin_tale(self, plan, sid)
                    self.kids_confirm = (sid, plan.answered) if plan.answered else None
                    self._pending_riddle = kids_modes.when_heard(self, plan)
                try:
                    kids_modes.finish(self, plan)
                except Exception as exc:  # The tale is on all the same.
                    self.logger.bind(tag=TAG).warning(f"Tale not recorded ({type(exc).__name__})")
                return None, kids_entry.tell(plan, wanted.topic)
            if plan and wanted.kind == kids_entry.MOVE and kids_state.open_game(self) and kids_state.answers_remark(self, plan.move, text):
                self._take_move(plan.move, sid, plan)
                return None, kids_entry.JUDGED_TALK
            told = kids_entry.told(self, wanted, plan)
            if told == kids_entry.NO_MOVE:
                self._refused_move = sid
            return plan, told
        except Exception as exc:
            self.logger.bind(tag=TAG).warning(f"start_mode failed ({type(exc).__name__})")
            return None, kids_entry.UNAVAILABLE

    def chat(self, query, depth=0, speaker=None, current_sentence_id=None):
        # speaker: 本轮声纹身份快照，随工具调用下传
        # 保存当前任务的sentence_id到局部变量，避免被新任务覆盖
        # Only direct top-level callers can claim a turn. A delayed worker must
        # never reclaim its old ID or inherit a newer one during recursion.
        if current_sentence_id is None:
            if depth != 0:
                self.logger.bind(tag=TAG).error("Recursive chat missing current_sentence_id")
                return None
            current_sentence_id = uuid.uuid4().hex
            self.sentence_id = current_sentence_id
            turn_record.begin(self, current_sentence_id, query, speaker=speaker)  # ai-robot: direct chat callers

        if self._turn_cancelled(current_sentence_id):
            return True

        # Finish routing before the ordinary chat entry check. Once story
        # handling starts, the next cancellation check follows the memory lookup.
        if depth == 0:
            if turn_repair.concerns(self, current_sentence_id):
                with self._turn_lock:
                    if not turn_repair.starts(self, current_sentence_id):
                        return True
            if self.drawing_to_delete and query:
                if self.drawing_to_delete.turn == self.turn_count:
                    kids_group.asked_since(self)
                if self._delete_drawing(query, speaker, current_sentence_id):
                    return True
            if step := chess.turn(self, query, current_sentence_id):
                self.turn_count = getattr(self, "turn_count", 0) + 1
                return self._reply_chess(step, current_sentence_id, query)
            move, right = humor.current_move(self, query), None
            if move.action in ("wrong", "quiz_unclear", "game_unclear", "game_talk") and lesson.claims(self, query) and not kids_entry.model_decides(self, query):
                move, right = humor.RiddleMove("ordinary"), kids_entry.right_beside(self, query)
            plan = kids_modes.route(self, query, speaker, move)
            move = plan.move
            if not plan.routine and kids_state.answers_remark(self, move, query):
                if not self._take_move(move, current_sentence_id, plan):
                    return True
                move = humor.RiddleMove("game_talk", "", self.active_riddle)
                plan = replace(plan, move=move)
            with self._turn_lock:
                if self._turn_cancelled(current_sentence_id):
                    return True
                self.kids_confirm = (current_sentence_id, right) if right else None
                if move.action == "ordinary":
                    kids_state.leave(self, getattr(self, "active_riddle", None), current_sentence_id)
                    self.active_riddle = self.last_humor = None
                elif move.action == "game_talk":
                    self.active_riddle = move.game
                else:
                    # An abort while picking must not truncate the preceding conversation.
                    self._playback_only_sid = current_sentence_id
                    if getattr(self.active_riddle, "offered", None) is not None:  # Also when the reply is no move of the game, as for a timer.
                        self.active_riddle = replace(self.active_riddle, offered=None)

        lesson_turn = None
        if query is not None:
            self.logger.bind(tag=TAG).info(f"大模型收到用户消息: {redact(query)}")
            if depth == 0:
                story_mode.on_user_turn(self, query)  # ai-robot: slower story with listened pauses
                if plan.story:  # The tale asked for before the question about the age.
                    self.story_active = True
                if move.action == "ordinary" and not kids_entry.model_decides(self, query):
                    lesson_turn = lesson.on_user_turn(self, query, speaker, current_sentence_id)

        # 为最顶层时新建会话ID和发送FIRST请求
        if depth == 0:
            self.turn_count = getattr(self, "turn_count", 0) + 1
            if move.action not in ("ordinary", "game_talk"):  # The model answers a "game_talk", and the game stays open.
                return self._reply_humor(move, current_sentence_id, query, speaker, plan)
            message = Message(role="user", content=voiceid.user_message(self, query, speaker))
            # The lesson hook read files: a newer turn, an abort, a wake or a close in the meantime owns the reply.
            # The lesson changes together with the first output, or not at all.
            # Turns without a lesson or a held reply publish as before, without the lock.
            with self._turn_lock if lesson_turn or turn_repair.concerns(self, current_sentence_id) else nullcontext():
                if lesson_turn and not lesson.commit(self, lesson_turn, current_sentence_id, message):
                    return True
                if turn_repair.replaced(self, current_sentence_id):  # Meanwhile, in the lesson hook.
                    return True
                turn_repair.publish(self, current_sentence_id, message)
                self.tts.tts_text_queue.put(
                    TTSMessageDTO(
                        sentence_id=current_sentence_id,
                        sentence_type=SentenceType.FIRST,
                        content_type=ContentType.ACTION,
                    )
                )
            if lesson_turn:
                lesson.save_notes(self, lesson_turn)
                lesson.record(self, current_sentence_id)
            unask = kids_boards.unask(self)
            with self._turn_lock:
                ours = not self._turn_cancelled(current_sentence_id)
                if ours:  # A late worker must not touch the state of a newer turn.
                    if unask and not self._pending_board:
                        self._pending_board = (current_sentence_id, unask)
                    kids_modes.settle(self, plan)
                    kids_modes.begin_story(self, plan, current_sentence_id)
                    self._pending_riddle = kids_modes.when_heard(self, plan)
            if ours:
                kids_modes.finish(self, plan)
                if move.action == "ordinary":
                    occasions.begin(self, current_sentence_id, query, speaker)
            turn_timing.begin_reply(self, current_sentence_id)
            tale_goes_on = thinking_filler.tale_goes_on(self, query)
            if not tale_goes_on:
                thinking_look.start(self, current_sentence_id)  # ai-robot: the eyes show the wait
            thinking_filler.arm(self, current_sentence_id, query, tale_goes_on)  # ai-robot: "Hmm, gondolkodom..." after 4 s silence

        # 设置最大递归深度，避免无限循环，可根据实际需求调整
        MAX_DEPTH = 5
        force_final_answer = False  # 标记是否强制最终回答

        if depth >= MAX_DEPTH:
            self.logger.bind(tag=TAG).debug(
                f"已达到最大工具调用深度 {MAX_DEPTH}，将强制基于现有信息回答"
            )
            force_final_answer = True
            # 添加系统指令，要求 LLM 基于现有信息回答
            self.dialogue.put(
                Message(
                    role="user",
                    content="[系统提示] 已达到最大工具调用次数限制，请你基于目前已经获取的所有信息，直接给出最终答案。不要再尝试调用任何工具。",
                )
            )

        # Snapshot ordinary tools before the memory wait, including direct_answer.
        functions = None if force_final_answer else llm_request.tools(self, current_sentence_id, depth)

        response_message = []

        def queue_llm_error():
            turn_record.flag(self, current_sentence_id, "error")  # ai-robot: LLM failure
            if self._turn_cancelled(current_sentence_id):
                return
            if "".join(response_message).strip() or not self._say_judged(current_sentence_id):
                self.tts.tts_text_queue.put(
                    TTSMessageDTO(
                        sentence_id=current_sentence_id,
                        sentence_type=SentenceType.MIDDLE,
                        content_type=ContentType.TEXT,
                        content_detail=get_system_error_response(self.config),
                    )
                )
            if depth == 0 and not self._turn_cancelled(current_sentence_id):
                self.tts.tts_text_queue.put(
                    TTSMessageDTO(
                        sentence_id=current_sentence_id,
                        sentence_type=SentenceType.LAST,
                        content_type=ContentType.ACTION,
                    )
                )

        try:
            # 使用带记忆的对话
            memory_str = None
            # 仅当query非空（代表用户询问）时查询记忆
            if self.memory is not None and query:
                future = asyncio.run_coroutine_threadsafe(
                    self.memory.query_memory(query), self.loop
                )
                memory_str = future.result()

            if self._turn_cancelled(current_sentence_id):
                return True

            # 仅在该说话人首次出现时把身份注入 system，之后靠对话历史首轮保留，
            # 避免每轮在 system 重复出现名字诱导模型反复称呼
            speaker_for_system = None
            # 展示名只取本轮数据（声纹快照 → query JSON），不读并发下会被覆盖的连接态
            cs = ""
            upstream = getattr(speaker, "upstream", speaker)
            if upstream is not None:
                cs = (upstream.name or "").strip()
            if not cs and depth == 0 and query:
                q = query.strip()
                if q.startswith("{") and q.endswith("}"):
                    try:
                        parsed = json.loads(q)
                        if isinstance(parsed, dict):
                            cs = str(parsed.get("speaker") or "").strip()
                    except (json.JSONDecodeError, TypeError, ValueError):
                        pass
            if cs and cs != UNKNOWN_SPEAKER_NAME and cs not in self.system_introduced_speakers:
                self.system_introduced_speakers.add(cs)
                speaker_for_system = cs

            messages, advertised_tools = llm_request.messages(self, self.dialogue, current_sentence_id, functions, memory_str, speaker_for_system)
            if functions is not None:
                llm_responses = direct.responses(self, query, depth, current_sentence_id, functions)
                if llm_responses is None:
                    turn_record.asked(self, current_sentence_id, messages, functions)
                    if depth == 0:
                        llm_responses = early_start.adopt(self, messages, functions, self.logger.bind(tag=TAG))
                llm_responses = llm_responses or self.llm.response_with_functions(
                    self.session_id, messages, functions=functions, **llm_select.marked(self.llm, "answer"),
                )
            else:
                turn_record.asked(self, current_sentence_id, messages, functions)
                llm_responses = self.llm.response(self.session_id, messages, **llm_select.marked(self.llm, "answer"))
        except Exception as e:
            if self._turn_cancelled(current_sentence_id):
                return True
            self.logger.bind(tag=TAG).error(f"LLM 处理出错 {redact(query)}: {redact(str(e))}")
            queue_llm_error()
            return None

        self._asked = (current_sentence_id, messages, functions)  # for _words_after_none()
        if "board_show" in advertised_tools:
            return self._board_response(llm_responses, advertised_tools, response_message, queue_llm_error,
                                        depth, speaker, current_sentence_id)

        # Keep the no-board stream and dispatch in sync with 065b053d.
        # Only unsolicited board_show calls need privacy and permission checks.
        tool_call_flag = False
        # 支持多个并行工具调用 - 使用列表存储
        tool_calls_list = []  # 格式: [{"id": "", "name": "", "arguments": ""}]
        content_arguments = ""
        tags = voiceid.TagFilter() if voiceid.enabled(self) else None
        talk = self_talk(self)
        emotion_flag = True

        def speak(content):
            response_message.append(content)
            self.tts.tts_text_queue.put(
                TTSMessageDTO(
                    sentence_id=current_sentence_id,
                    sentence_type=SentenceType.MIDDLE,
                    content_type=ContentType.TEXT,
                    content_detail=content,
                )
            )

        try:
            if self._turn_cancelled(current_sentence_id):
                return True
            for response in llm_responses:
                if self._turn_cancelled(current_sentence_id):
                    break
                if self.intent_type == "function_call" and functions is not None:
                    content, tools_call = response
                    if "content" in response:
                        content = response["content"]
                        tools_call = None
                    if content or tools_call:
                        turn_timing.mark(self, "llm_first", only_once=True, sid=current_sentence_id)
                    if content is not None and len(content) > 0:
                        content_arguments += content

                    if not tool_call_flag and content_arguments.startswith("<tool_call>"):
                        # print("content_arguments", content_arguments)
                        tool_call_flag = True

                    if tools_call is not None and len(tools_call) > 0:
                        if talk.held and (rest := talk.finish()):
                            speak(rest)
                        tool_call_flag = True
                        self._merge_tool_calls(tool_calls_list, tools_call)

                    # 流式提取 direct_answer 的 response 参数，实时送 TTS
                    # 使用安全缓冲区，防止 JSON 闭合符号泄漏到 TTS
                    _DA_STREAM_BUFFER = 5
                    for tc in tool_calls_list:
                        if not isolated(self) and tc["name"] == "direct_answer" and tc.get("arguments"):
                            da_text = self._extract_direct_answer_response(tc["arguments"], tags is not None)
                            sent_len = tc.get("_da_sent", 0)
                            if da_text and len(da_text) > sent_len:
                                safe_end = max(sent_len, len(da_text) - _DA_STREAM_BUFFER)
                                if safe_end > sent_len:
                                    new_part = self._direct_part(tc, da_text[sent_len:safe_end])
                                    tc["_da_sent"] = safe_end  # Also when it is held back or dropped.
                                    # 清理 delta 中可能泄漏的 JSON 闭合垃圾
                                    new_part = self._clean_direct_part(tc, new_part)
                                    if new_part:
                                        if self._turn_cancelled(current_sentence_id):
                                            return True
                                        self._judged_begun = current_sentence_id
                                        self.tts.tts_text_queue.put(
                                            TTSMessageDTO(
                                                sentence_id=current_sentence_id,
                                                sentence_type=SentenceType.MIDDLE,
                                                content_type=ContentType.TEXT,
                                                content_detail=new_part,
                                            )
                                        )
                else:
                    content = response
                    if content:
                        turn_timing.mark(self, "llm_first", only_once=True, sid=current_sentence_id)

                # Filter before provider-specific TTS queues, subtitles and partial history.
                if tags and content and not tool_call_flag:
                    content = tags.push(content)
                if content and not tool_call_flag:
                    content = talk.push(content)

                # Send one emotion for the first nonblank text in this response.
                if emotion_flag and content is not None and content.strip():
                    if (self.features or {}).get("emoji", True):
                        asyncio.run_coroutine_threadsafe(
                            textUtils.get_emotion(self, content),
                            self.loop,
                        )
                    emotion_flag = False

                if content is not None and len(content) > 0:
                    if not tool_call_flag:
                        if self._turn_cancelled(current_sentence_id):
                            return True
                        speak(content)
            if not self._turn_cancelled(current_sentence_id):
                if rest := talk.finish():
                    speak(rest)
                self._after_self_talk(talk, tool_call_flag, speak, current_sentence_id)
        except Exception as e:
            if self._turn_cancelled(current_sentence_id):
                return True
            if not tool_call_flag and (rest := talk.finish()):
                speak(rest)
            self.logger.bind(tag=TAG).error(f"LLM stream processing error: {redact(str(e))}")
            queue_llm_error()
            return
        finally:
            # Closing the provider generator runs its HTTP stream cleanup.
            close_stream = getattr(llm_responses, "close", None)
            if close_stream is not None:
                try:
                    close_stream()
                except Exception as e:
                    self.logger.bind(tag=TAG).debug(f"LLM stream close failed: {redact(str(e))}")

        # Even a complete-looking tool call may belong to an interrupted stream.
        if self._turn_cancelled(current_sentence_id):
            # Plain abort (no newer turn yet): keep the spoken part of a text reply in history, as latest upstream
            # does, so the next request does not carry two user messages in a row. Never for a superseded turn
            # (its new user message may already be in the dialogue) and never for tool calls.
            if ((depth == 0 or getattr(self, "story_resumes", False)) and response_message and not tool_call_flag  # A resumed tale comes after its tools.
                    and current_sentence_id == self.sentence_id):
                partial = "".join(response_message)
                self.tts.store_tts_text(current_sentence_id, partial)
                self.dialogue.put(Message(role="assistant", content=partial))
                spoken_history.after_put(self, current_sentence_id, unfinished=getattr(self, "story_active", False))
            return True

        # Handle tool calls.
        if tool_call_flag:
            bHasError = False
            # Parse legacy text-form calls.
            if len(tool_calls_list) == 0 and content_arguments:
                a = extract_json_from_string(content_arguments)
                if a is not None:
                    try:
                        content_arguments_json = json.loads(a)
                        if isinstance(content_arguments_json, dict) and content_arguments_json.get("name") == "board_show":
                            content_arguments_json["arguments"] = {}
                        tool_calls_list.append(
                            {
                                "id": str(uuid.uuid4().hex),
                                "name": content_arguments_json["name"],
                                "arguments": json.dumps(
                                    content_arguments_json["arguments"],
                                    ensure_ascii=False,
                                ),
                            }
                        )
                    except Exception as e:
                        bHasError = True
                        response_message.append(voiceid.output(self, a))
                else:
                    bHasError = True
                    response_message.append(voiceid.output(self, content_arguments))
                if bHasError:
                    turn_record.flag(self, current_sentence_id, "error")  # ai-robot: malformed call
                    self.logger.bind(tag=TAG).error(
                        f"function call error: {redact(content_arguments)}"
                    )

            if isolated(self) and (bHasError or any(
                    not self.func_handler.has_tool(call["name"]) for call in tool_calls_list)):
                queue_llm_error()
                return True

            if not bHasError and len(tool_calls_list) > 0:
                # Handle the virtual direct_answer tool.
                direct_answer_calls = [tc for tc in tool_calls_list if tc["name"] == "direct_answer"]
                real_tool_calls = [tc for tc in tool_calls_list if tc["name"] != "direct_answer"]

                if direct_answer_calls:
                    self.logger.bind(tag=TAG).debug(
                        f"模型选择 direct_answer，流式已播报，写入对话历史"
                    )
                    for tc in direct_answer_calls:
                        if self._turn_cancelled(current_sentence_id):
                            return True
                        da_response = self._extract_direct_answer_response(tc.get("arguments", "{}"), tags is not None)
                        if da_response:
                            # Flush the unsent tail.
                            sent_len = tc.get("_da_sent", 0)
                            remaining, da_response = self._direct_rest(tc, da_response, sent_len)
                            if remaining:
                                remaining = self._clean_direct_part(tc, remaining)
                                if remaining:
                                    if self._turn_cancelled(current_sentence_id):
                                        return True
                                    self.tts.tts_text_queue.put(
                                        TTSMessageDTO(
                                            sentence_id=current_sentence_id,
                                            sentence_type=SentenceType.MIDDLE,
                                            content_type=ContentType.TEXT,
                                            content_detail=remaining,
                                        )
                                    )
                            # Store the reply in history.
                            if self._turn_cancelled(current_sentence_id):
                                return True
                            if not da_response:
                                continue
                            da_response = self._clean_response_garbage(da_response)
                            self.tts.store_tts_text(current_sentence_id, da_response)
                            self.dialogue.put(Message(role="assistant", content=da_response))

                    if not real_tool_calls:
                        self._after_direct(direct_answer_calls, response_message, current_sentence_id)
                        if depth == 0 and not self._turn_cancelled(current_sentence_id):
                            self.tts.tts_text_queue.put(
                                TTSMessageDTO(
                                    sentence_id=current_sentence_id,
                                    sentence_type=SentenceType.LAST,
                                    content_type=ContentType.ACTION,
                                )
                            )
                        return

                    tool_calls_list = real_tool_calls

            if not bHasError and len(tool_calls_list) > 0:
                self.logger.bind(tag=TAG).debug(
                    f"检测到 {len(tool_calls_list)} 个工具调用"
                )
                self._note_players(tool_calls_list, current_sentence_id)

                # Text already spoken during streaming.
                streamed_text = ""
                if len(response_message) > 0:
                    streamed_text = "".join(response_message)
                    self.tts.store_tts_text(current_sentence_id, streamed_text)
                response_message.clear()

                # Collect futures for parallel tool calls.
                futures_with_data = []
                observations = {}  # ai-robot: keep metadata out of the tool payload

                def cancel_pending_tools():
                    for pending, _, _ in futures_with_data:
                        pending.cancel()

                async def invoke_tool(data):
                    # The turn may have changed while waiting for the event loop.
                    if self._turn_cancelled(current_sentence_id):
                        return None
                    if not await turn_repair.may_run(self, current_sentence_id, data.get("name")):
                        return None
                    return await thinking_filler.during(self, current_sentence_id, data, self.func_handler.handle_llm_function_call(
                        self, data, speaker=speaker
                    ))

                for tool_call_data in tool_calls_list:
                    if self._turn_cancelled(current_sentence_id):
                        cancel_pending_tools()
                        return True
                    if tool_call_data["name"] == "board_show":
                        tool_call_data = dict(tool_call_data, arguments="{}")
                    self.logger.bind(tag=TAG).debug(
                        f"function_name={tool_call_data['name']}, function_id={tool_call_data['id']}, function_arguments={redact(tool_call_data['arguments'])}"
                    )

                    # Report the tool call.
                    tool_input = voiceid.output(self, json.loads(tool_call_data.get("arguments") or "{}"))
                    enqueue_tool_report(self, tool_call_data['name'], tool_input)
                    # ai-robot: track calls even when the turn is interrupted.
                    observations[id(tool_call_data)] = turn_record.tool_start(
                        self, current_sentence_id, tool_call_data, tool_input)

                    future = asyncio.run_coroutine_threadsafe(
                        invoke_tool(tool_call_data), self.loop
                    )
                    futures_with_data.append((future, tool_call_data, tool_input))

                # Use the configured per-tool timeout.
                tool_call_timeout = int(self.config.get("tool_call_timeout", 30))
                # Wait for the concurrent calls to finish.
                tool_results = []

                for future, tool_call_data, tool_input in futures_with_data:
                    try:
                        # Poll for barge-in without resetting the per-tool timeout.
                        deadline = time.monotonic() + tool_failure.time_limit(tool_call_data["name"], tool_call_timeout)
                        while True:
                            if self._turn_cancelled(current_sentence_id):
                                cancel_pending_tools()
                                return True
                            remaining = max(0, deadline - time.monotonic())
                            try:
                                result = future.result(timeout=min(0.2, remaining))
                                break
                            except FutureTimeoutError:
                                if future.done():
                                    # Completion raced the poll, or the tool itself timed out.
                                    result = future.result()
                                    break
                                if time.monotonic() >= deadline:
                                    raise
                        if self._turn_cancelled(current_sentence_id):
                            cancel_pending_tools()
                            return True
                        if result is None:
                            self.logger.bind(tag=TAG).error(
                                f"Tool {tool_call_data['name']} returned no result"
                            )
                            result = ActionResponse(
                                action=Action.ERROR, result=tool_failure.FAILED
                            )
                        tool_results.append((result, tool_call_data))
                        # ai-robot: the spoken reply may differ from this tool result.
                        turn_record.tool_end(self, current_sentence_id, observations[id(tool_call_data)],
                                             result.result or result.response,
                                             result.action in (Action.ERROR, Action.NOTFOUND))
                        # Report the tool result.
                        enqueue_tool_report(
                            self, tool_call_data['name'], tool_input,
                            voiceid.output(self, str(result.result)) if result.result else None, report_tool_call=False
                        )

                    except Exception as e:
                        if self._turn_cancelled(current_sentence_id):
                            cancel_pending_tools()
                            return True
                        self.logger.bind(tag=TAG).error(
                            f"工具调用超时或异常: {tool_call_data['name']}, 错误: {redact(str(e))}"
                        )
                        # ai-robot: store exception type only.
                        turn_record.tool_end(self, current_sentence_id, observations[id(tool_call_data)],
                                             type(e).__name__, True)
                        # Return an error on timeout.
                        tool_results.append((
                            ActionResponse(action=Action.ERROR, result=tool_failure.FAILED),
                            tool_call_data
                        ))
                        # Report the tool error.
                        enqueue_tool_report(self, tool_call_data['name'], tool_input, str(e), report_tool_call=False)

                # Process tool results together.
                if self._turn_cancelled(current_sentence_id):
                    return True
                # Commit the preamble only if the turn survived the tool wait.
                if streamed_text:
                    self.dialogue.put(Message(role="assistant", content=streamed_text))
                    spoken_history.after_put(self, current_sentence_id)
                if tool_results:
                    self._handle_function_result(
                        tool_results, depth=depth, streamed_text=streamed_text,
                        speaker=speaker, current_sentence_id=current_sentence_id,
                    )

        return self._finish_response(response_message, depth, current_sentence_id, tool_call_flag)

    def _board_response(self, llm_responses, advertised_tools, response_message, queue_llm_error,
                        depth, speaker, current_sentence_id):
        """Scan framed calls only for requests that advertised board_show."""
        marks = kids_boards.marks(self, current_sentence_id)
        tool_calls_list = []
        tool_call_flag = False
        content_arguments = ""
        pending = ""
        tags = voiceid.TagFilter() if voiceid.enabled(self) else None
        talk = self_talk(self)
        emotion_flag = True

        def emotion(content):
            nonlocal emotion_flag
            if emotion_flag and content and content.strip():
                if (self.features or {}).get("emoji", True):
                    asyncio.run_coroutine_threadsafe(textUtils.get_emotion(self, content), self.loop)
                emotion_flag = False

        def speak(content, last=False):
            if tags and content:
                content = tags.push(content)
            content = talk.push(content) + (talk.finish() if last else "")
            if marks:
                content = marks.push(content) + (marks.finish() if last else "")
            emotion(content)
            if self._turn_cancelled(current_sentence_id):
                return False
            if not content:
                return True
            response_message.append(content)
            self.tts.tts_text_queue.put(
                TTSMessageDTO(
                    sentence_id=current_sentence_id,
                    sentence_type=SentenceType.MIDDLE,
                    content_type=ContentType.TEXT,
                    content_detail=content,
                )
            )
            return True

        def held():
            """A sentence that may be self-talk, or text behind a marker without an end. In direct_answer it comes with the
            rest of that call."""
            return talk.held or talk.thinking or marks and marks.mark is not None and not any(tc["name"] == "direct_answer" for tc in tool_calls_list)

        try:
            if self._turn_cancelled(current_sentence_id):
                return True
            for response in llm_responses:
                if self._turn_cancelled(current_sentence_id):
                    break
                if isinstance(response, dict):
                    content, tools_call = response["content"], None
                else:
                    content, tools_call = response
                if content or tools_call:
                    turn_timing.mark(self, "llm_first", only_once=True, sid=current_sentence_id)
                if tools_call:
                    if (pending or held()) and not speak(pending, last=True):
                        return True
                    pending = ""
                    tool_call_flag = True
                    self._merge_tool_calls(tool_calls_list, tools_call)

                # Hold back the tail so direct_answer never speaks closing JSON syntax.
                _DA_STREAM_BUFFER = 5
                for tc in tool_calls_list:
                    if not isolated(self) and tc["name"] == "direct_answer" and tc.get("arguments"):
                        da_text = self._extract_direct_answer_response(tc["arguments"], tags is not None)
                        sent_len = tc.get("_da_sent", 0)
                        if da_text and len(da_text) > sent_len:
                            safe_end = max(sent_len, len(da_text) - _DA_STREAM_BUFFER)
                            if safe_end > sent_len:
                                new_part = self._direct_part(tc, da_text[sent_len:safe_end])
                                tc["_da_sent"] = safe_end  # Also when it is held back or dropped, or inside a marker.
                                if marks:
                                    new_part = marks.push(new_part)  # Before the clean-up, which takes "]]" for JSON.
                                new_part = self._clean_direct_part(tc, new_part)
                                if new_part:
                                    if self._turn_cancelled(current_sentence_id):
                                        return True
                                    self._judged_begun = current_sentence_id
                                    self.tts.tts_text_queue.put(
                                        TTSMessageDTO(
                                            sentence_id=current_sentence_id,
                                            sentence_type=SentenceType.MIDDLE,
                                            content_type=ContentType.TEXT,
                                            content_detail=new_part,
                                        )
                                    )

                if tool_calls_list:
                    emotion(content)
                elif content:
                    if tool_call_flag:
                        content_arguments += content
                    else:
                        if pending or "<" in content:
                            content, pending, content_arguments = _split_tool_text(pending + content)
                            tool_call_flag = bool(content_arguments)
                        if not speak(content):
                            return True
                if self._turn_cancelled(current_sentence_id):
                    return True
            if not self._turn_cancelled(current_sentence_id):  # A cancelled turn keeps below what was spoken.
                if (pending or held()) and not speak(pending, last=True):
                    return True
                self._after_self_talk(talk, tool_call_flag, speak, current_sentence_id)
        except Exception as e:
            if self._turn_cancelled(current_sentence_id):
                return True
            if (pending or held()) and not speak(pending, last=True):
                return True
            error = type(e).__name__ if tool_call_flag else redact(str(e))
            self.logger.bind(tag=TAG).error(f"LLM stream processing error: {error}")
            queue_llm_error()
            return
        finally:
            # Closing the provider generator runs its HTTP stream cleanup.
            close_stream = getattr(llm_responses, "close", None)
            if close_stream is not None:
                try:
                    close_stream()
                except Exception as e:
                    error = type(e).__name__ if tool_call_flag else redact(str(e))
                    self.logger.bind(tag=TAG).debug(f"LLM stream close failed: {error}")

        # Even a complete-looking tool call may belong to an interrupted stream.
        if self._turn_cancelled(current_sentence_id):
            # Plain abort (no newer turn yet): keep the spoken part of a text reply in history, as latest upstream
            # does, so the next request does not carry two user messages in a row. Never for a superseded turn
            # (its new user message may already be in the dialogue) and never for tool calls.
            if ((depth == 0 or getattr(self, "story_resumes", False)) and response_message and not tool_call_flag  # A resumed tale comes after its tools.
                    and current_sentence_id == self.sentence_id):
                partial = "".join(response_message)
                self.tts.store_tts_text(current_sentence_id, partial)
                self.dialogue.put(Message(role="assistant", content=partial))
                spoken_history.after_put(self, current_sentence_id, unfinished=getattr(self, "story_active", False))
            return True

        # 处理function call
        if tool_call_flag:
            if not tool_calls_list:
                try:
                    tool_calls_list.append(_text_tool_call(content_arguments))
                except Exception:
                    self.logger.bind(tag=TAG).error("Malformed function call")
                    queue_llm_error()
                    return True

            if isolated(self) and any(
                    not self.func_handler.has_tool(call["name"], advertised_tools=advertised_tools)
                    for call in tool_calls_list):
                queue_llm_error()
                return True

            if tool_calls_list:
                # 处理 direct_answer 虚拟工具
                direct_answer_calls = [tc for tc in tool_calls_list if tc["name"] == "direct_answer"]
                real_tool_calls = [tc for tc in tool_calls_list if tc["name"] != "direct_answer"]

                if direct_answer_calls:
                    self.logger.bind(tag=TAG).debug(
                        f"模型选择 direct_answer，流式已播报，写入对话历史"
                    )
                    for tc in direct_answer_calls:
                        if self._turn_cancelled(current_sentence_id):
                            return True
                        da_response = self._extract_direct_answer_response(tc.get("arguments", "{}"), tags is not None)
                        if da_response:
                            # 刷新流式缓冲区中未发送的部分
                            sent_len = tc.get("_da_sent", 0)
                            remaining, da_response = self._direct_rest(tc, da_response, sent_len)
                            if marks:
                                remaining = marks.push(remaining) + marks.finish()
                            if remaining:
                                remaining = self._clean_direct_part(tc, remaining)
                                if remaining:
                                    if self._turn_cancelled(current_sentence_id):
                                        return True
                                    self.tts.tts_text_queue.put(
                                        TTSMessageDTO(
                                            sentence_id=current_sentence_id,
                                            sentence_type=SentenceType.MIDDLE,
                                            content_type=ContentType.TEXT,
                                            content_detail=remaining,
                                        )
                                    )
                            # 写入对话历史
                            if self._turn_cancelled(current_sentence_id):
                                return True
                            if not da_response:
                                continue
                            if marks:
                                da_response = kids_boards.without_marks(da_response)
                            da_response = self._clean_response_garbage(da_response)
                            if any(c.isalnum() for c in da_response):
                                self.board_spoken_sid = current_sentence_id
                                self.board_spoken_text = (current_sentence_id, da_response)
                            self.tts.store_tts_text(current_sentence_id, da_response)
                            self.dialogue.put(Message(role="assistant", content=da_response))

                    if not real_tool_calls:
                        self._after_direct(direct_answer_calls, response_message, current_sentence_id)
                        if depth == 0 and not self._turn_cancelled(current_sentence_id):
                            self.tts.tts_text_queue.put(
                                TTSMessageDTO(
                                    sentence_id=current_sentence_id,
                                    sentence_type=SentenceType.LAST,
                                    content_type=ContentType.ACTION,
                                )
                            )
                        return

                    tool_calls_list = real_tool_calls

            if tool_calls_list:
                self.logger.bind(tag=TAG).debug(
                    f"检测到 {len(tool_calls_list)} 个工具调用"
                )
                self._note_players(tool_calls_list, current_sentence_id)

                # LLM 流式阶段已播报过的文本
                streamed_text = ""
                if len(response_message) > 0:
                    streamed_text = "".join(response_message)
                    if any(c.isalnum() for c in streamed_text):
                        self.board_spoken_sid = current_sentence_id
                        self.board_spoken_text = (current_sentence_id, streamed_text)
                    self.tts.store_tts_text(current_sentence_id, streamed_text)
                response_message.clear()

                # 收集所有工具调用的 Future
                futures_with_data = []

                def cancel_pending_tools():
                    for pending, *_ in futures_with_data:
                        pending.cancel()

                async def invoke_tool(data):
                    # The turn may have changed while waiting for the event loop.
                    if self._turn_cancelled(current_sentence_id):
                        return None
                    if not await turn_repair.may_run(self, current_sentence_id, data.get("name")):
                        return None
                    return await thinking_filler.during(self, current_sentence_id, data, self.func_handler.handle_llm_function_call(
                        self, data, speaker=speaker, advertised_tools=advertised_tools
                    ))

                def start_tool(tool_call_data):
                    # Only the executor needs the bodies. RECORD and REQLLM share the safe copy.
                    invocation = tool_call_data
                    if tool_call_data["name"] == "board_show":
                        tool_input = board.report_input(tool_call_data)
                        tool_call_data = dict(tool_call_data, arguments=json.dumps(tool_input))
                    else:
                        tool_input = json.loads(tool_call_data.get("arguments") or "{}")
                    tool_input = voiceid.output(self, tool_input)
                    self.logger.bind(tag=TAG).debug(
                        f"function_name={tool_call_data['name']}, function_id={tool_call_data['id']}, "
                        f"function_arguments={redact(tool_input)}"
                    )
                    enqueue_tool_report(self, tool_call_data['name'], tool_input)
                    # ai-robot: track calls even when the turn is interrupted.
                    observation = turn_record.tool_start(
                        self, current_sentence_id, tool_call_data, tool_input)

                    future = asyncio.run_coroutine_threadsafe(
                        invoke_tool(invocation), self.loop
                    )
                    futures_with_data.append((future, tool_call_data, tool_input, observation))

                try:
                    tool_call_timeout = int(self.config.get("tool_call_timeout", 30))
                    for call in tool_calls_list:
                        if self._turn_cancelled(current_sentence_id):
                            cancel_pending_tools()
                            return True
                        start_tool(call)
                except Exception:
                    cancel_pending_tools()
                    queue_llm_error()
                    return True

                # 等待协程结束（实际等待时长为最慢的那个）
                tool_results = []

                for future, tool_call_data, tool_input, observation in futures_with_data:
                    try:
                        # Poll for barge-in without resetting the per-tool timeout.
                        deadline = time.monotonic() + tool_failure.time_limit(tool_call_data["name"], tool_call_timeout)
                        while True:
                            if self._turn_cancelled(current_sentence_id):
                                cancel_pending_tools()
                                return True
                            remaining = max(0, deadline - time.monotonic())
                            try:
                                result = future.result(timeout=min(0.2, remaining))
                                break
                            except FutureTimeoutError:
                                if future.done():
                                    # Completion raced the poll, or the tool itself timed out.
                                    result = future.result()
                                    break
                                if time.monotonic() >= deadline:
                                    raise
                        if self._turn_cancelled(current_sentence_id):
                            cancel_pending_tools()
                            return True
                        if result is None:
                            self.logger.bind(tag=TAG).error(
                                f"Tool {tool_call_data['name']} returned no result"
                            )
                            result = ActionResponse(
                                action=Action.ERROR, result=tool_failure.FAILED
                            )
                    except Exception as e:
                        if self._turn_cancelled(current_sentence_id):
                            cancel_pending_tools()
                            return True
                        error = "error" if tool_call_data["name"] == "board_show" else str(e)
                        self.logger.bind(tag=TAG).error(
                            f"Tool call failed: {tool_call_data['name']}, {redact(error)}"
                        )
                        result = ActionResponse(action=Action.ERROR, result=tool_failure.FAILED)
                        failure = type(e).__name__
                    else:
                        failure = None

                    try:
                        if failure:
                            turn_record.tool_end(self, current_sentence_id, observation, failure, True)
                            reported = error
                        else:
                            reported = result.result
                            if tool_call_data["name"] == "board_show":
                                reported = board.outcome(reported)
                            turn_record.tool_end(self, current_sentence_id, observation,
                                                 reported or result.response,
                                                 result.action in (Action.ERROR, Action.NOTFOUND))
                            reported = voiceid.output(self, str(reported)) if reported else None
                        enqueue_tool_report(self, tool_call_data["name"], tool_input, reported, report_tool_call=False)
                    except Exception:
                        cancel_pending_tools()
                        queue_llm_error()
                        return True
                    tool_results.append((result, tool_call_data))

                # 统一处理工具调用结果
                if self._turn_cancelled(current_sentence_id):
                    return True
                # Commit the preamble only if the turn survived the tool wait.
                if streamed_text:
                    self.dialogue.put(Message(role="assistant", content=streamed_text))
                    spoken_history.after_put(self, current_sentence_id)
                if tool_results:
                    self._handle_function_result(
                        tool_results, depth=depth, streamed_text=streamed_text,
                        speaker=speaker, current_sentence_id=current_sentence_id,
                    )

        return self._finish_response(response_message, depth, current_sentence_id, tool_call_flag)

    def _after_self_talk(self, talk, tool_call_flag, speak, sentence_id):
        """One line instead of silence when the model only talked to itself. The dropped text is never logged."""
        if talk.dropped:
            self.logger.bind(tag=TAG).warning(f"Dropped self-talk of the model: {talk.dropped} characters")
            # Behind a tool call the child may have heard something before it.
            # After a judged move its result is said: the move has counted, so the child has nothing to repeat.
            if talk.lost and not tool_call_flag and not self.tts.get_tts_text(sentence_id) and not self._say_judged(sentence_id):
                speak(FALLBACK)

    def _direct_part(self, call, text):
        """The next piece of a streamed direct_answer, without the model's self-talk."""
        if "_talk" not in call:
            call["_talk"] = self_talk(self)
        return call["_talk"].push(text)

    def _clean_direct_part(self, call, text):
        """What this piece adds to the clean answer. The pieces together are the text that is kept: a space or a quotation mark at the end, which may
        be JSON, waits for the next piece."""
        before = self._clean_response_garbage(call.get("_raw", ""))
        call["_raw"] = call.get("_raw", "") + text
        return self._clean_response_garbage(call["_raw"])[len(before):]

    def _direct_rest(self, call, text, sent):
        """The end of a direct_answer: (what is still to be said, the whole answer for the history), without self-talk."""
        rest = self._direct_part(call, text[sent:])
        talk = call["_talk"]
        rest += talk.finish()
        if not talk.dropped:
            return rest, text
        self.logger.bind(tag=TAG).warning(f"Dropped self-talk of the model: {talk.dropped} characters")
        if talk.lost:
            return "", ""
        whole = SelfTalk(talk.names)
        return rest, whole.push(text) + whole.finish()

    def _after_direct(self, calls, response_message, sentence_id):
        """Behind the last direct_answer: a judged move's result when all were empty, or the line for a reply of thoughts only, as in _after_self_talk."""
        if self._say_judged(sentence_id) or not any("_talk" in call and call["_talk"].lost for call in calls) or self.tts.get_tts_text(sentence_id) \
                or self._turn_cancelled(sentence_id):
            return
        text = "".join(response_message)
        if not any(c.isalnum() for c in text):
            text = FALLBACK
            self.tts.tts_text_queue.put(
                TTSMessageDTO(sentence_id=sentence_id, sentence_type=SentenceType.MIDDLE, content_type=ContentType.TEXT, content_detail=text))
        self.tts.store_tts_text(sentence_id, text)
        self.dialogue.put(Message(role="assistant", content=text))

    def _words_after_none(self, sentence_id):
        """About one answer in 200 is a lone emoji. The model is asked once more, so that the child need not repeat the sentence."""
        asked, messages, functions = getattr(self, "_asked", None) or (None, None, None)
        if asked != sentence_id or functions is None:
            return FALLBACK
        last = max((i for i, m in enumerate(messages) if m["role"] == "system"), default=None)
        if last is None:
            return FALLBACK
        note = "\nYour reply just now had no words. Reply with one or two spoken sentences, without a tool."
        messages = [{**m, "content": m["content"] + note} if i == last else m for i, m in enumerate(messages)]
        talk, text = self_talk(self), ""
        try:
            turn_record.asked(self, sentence_id, messages, functions)
            for part, calls in self.llm.response_with_functions(self.session_id, messages, functions=functions, **llm_select.marked(self.llm, "answer")):
                if calls or self._turn_cancelled(sentence_id):
                    break
                text += talk.push(part or "")
            text += talk.finish()
        except Exception as e:
            self.logger.bind(tag=TAG).warning(f"No words the second time either: {type(e).__name__}")
        if voiceid.enabled(self):
            text = voiceid.clean(text)
        return text if any(c.isalnum() for c in text) else FALLBACK

    def _finish_response(self, response_message, depth, current_sentence_id, acted=False):
        # 存储对话内容
        if self._turn_cancelled(current_sentence_id):
            return True
        if not any(c.isalnum() for c in "".join(response_message)):
            if depth == 0 and not acted and thread_adapter.may_be_quiet(self, current_sentence_id):
                self.logger.bind(tag=TAG).info("Others are talking: no reply")
                turn_record.flag(self, current_sentence_id, "quiet")
                response_message[:] = [thread_adapter.QUIET_MARK]
                if thread_adapter.may_doze(self, current_sentence_id):
                    self.logger.bind(tag=TAG).info("Nobody talks to him: he goes to sleep")
                    turn_record.flag(self, current_sentence_id, "dozed")
                    self.close_after_chat = self.slept_by_itself = True  # Closed behind LAST.
            elif not self._say_judged(current_sentence_id) and depth == 0 and not acted and not self.tts.get_tts_text(current_sentence_id):
                # A rare answer without a word and without an error. Silence would leave the child waiting.
                self.logger.bind(tag=TAG).warning("The model answered without a word")
                text = self._words_after_none(current_sentence_id)
                if self._turn_cancelled(current_sentence_id):
                    return True
                response_message.append(text)
                self.tts.tts_text_queue.put(
                    TTSMessageDTO(
                        sentence_id=current_sentence_id,
                        sentence_type=SentenceType.MIDDLE,
                        content_type=ContentType.TEXT,
                        content_detail=text,
                    )
                )
        if len(response_message) > 0:
            text_buff = "".join(response_message)
            self.tts.store_tts_text(current_sentence_id, text_buff)
            self.dialogue.put(Message(role="assistant", content=text_buff))
            spoken_history.after_put(self, current_sentence_id)

        # Abort already sent stop. Only the active outer turn can send LAST.
        if depth == 0 and not self._turn_cancelled(current_sentence_id):
            self.tts.tts_text_queue.put(
                TTSMessageDTO(
                    sentence_id=current_sentence_id,
                    sentence_type=SentenceType.LAST,
                    content_type=ContentType.ACTION,
                )
            )
            # 使用lambda延迟计算，只有在DEBUG级别时才执行get_llm_dialogue()
            self.logger.bind(tag=TAG).debug(
                lambda: json.dumps(
                    redact(self.dialogue.get_llm_dialogue()), indent=4, ensure_ascii=False
                )
            )

        return True

    def _handle_function_result(
        self, tool_results, depth, streamed_text="", speaker=None, *, current_sentence_id
    ):
        thread_adapter.tools(self, current_sentence_id, tool_results)
        need_llm_tools = []
        record_tools = []
        mode, entered = None, False

        for result, tool_call_data in tool_results:
            if self._turn_cancelled(current_sentence_id):
                return
            if result.action == Action.ENTER:  # ai-robot: only the first one counts
                told = "Only one mode at a time."
                if not entered:
                    entered = True
                    mode, told = self._prepare_mode(result.response, current_sentence_id, speaker)
                need_llm_tools.append((ActionResponse(Action.REQLLM, told), tool_call_data))  # Only recorded if a mode speaks.
                continue
            if result.action in (Action.NOTFOUND, Action.ERROR):  # ai-robot: an error text is for programmers, often Chinese. The model tells it.
                told = " ".join(voiceid.output(self, str(result.response or result.result or "")).split())[:200]
                need_llm_tools.append((ActionResponse(Action.REQLLM, f"{direct.FAILED} Error: {told}" if told else direct.FAILED),
                                       dict(tool_call_data, arguments="{}") if tool_call_data["name"] in board.TOOLS else tool_call_data))  # No drawing in the history.
                continue
            if result.action == Action.RESPONSE:
                text = voiceid.output(self, result.response or result.result)
                # ai-robot: drop the sentences the model already said before the call (e.g. a greeting).
                if streamed_text and tool_call_data["name"] not in (board.KEEP, board.BAGS):  # Its question is said whole, or no yes counts.
                    from core.utils.spoken_dedupe import unspoken_part

                    text = unspoken_part(text, streamed_text)
                if not text:
                    self.logger.bind(tag=TAG).debug(
                        f"Skipping duplicate TTS for tool {tool_call_data['name']}, already streamed"
                    )
                else:
                    self.tts.tts_one_sentence(
                        self, ContentType.TEXT, content_detail=text, sentence_id=current_sentence_id
                    )
                    self.tts.store_tts_text(current_sentence_id, text)
                if self._turn_cancelled(current_sentence_id):
                    return
                if text:  # the streamed part is already in the dialogue
                    self.dialogue.put(Message(role="assistant", content=text))
            elif result.action == Action.REQLLM:
                need_llm_tools.append((result, tool_call_data))
            elif result.action == Action.RECORD:
                record_tools.append((result, tool_call_data))
            else:
                pass

        if mode:  # The prepared mode has the last word in this turn.
            record_tools, need_llm_tools = need_llm_tools + record_tools, []
        # Action.RECORD：写入完整工具调用链（assistant(tool_calls) → tool(result) → assistant(response)）
        # 模型从历史中学到工具调用模式，不额外调用LLM
        if self._turn_cancelled(current_sentence_id):
            return
        if record_tools:
            # 构造 assistant 消息（含 tool_calls），记录"模型调用了哪些工具"
            all_tool_calls = [
                {
                    "id": tool_call_data["id"],
                    "function": {
                        "arguments": (
                            "{}"
                            if tool_call_data["arguments"] == ""
                            else tool_call_data["arguments"]
                        ),
                        "name": tool_call_data["name"],
                    },
                    "type": "function",
                    "index": idx,
                }
                for idx, (_, tool_call_data) in enumerate(record_tools)
            ]
            self.dialogue.put(Message(role="assistant", tool_calls=voiceid.output(self, all_tool_calls)))

            # 写入每条工具的执行结果，记录"工具返回了什么"
            for result, tool_call_data in record_tools:
                text = voiceid.output(self, result.result or "")
                self.dialogue.put(
                    Message(
                        role="tool",
                        tool_call_id=(
                            str(uuid.uuid4())
                            if tool_call_data["id"] is None
                            else tool_call_data["id"]
                        ),
                        content=text,
                    )
                )

            # 用固定文本作为最终回复，补全标准三段式，保证下一条消息是 user 而非接 tool
            response_parts = []
            for result, _ in record_tools:
                resp = voiceid.output(self, result.response or result.result)
                if resp:
                    response_parts.append(resp)
            if response_parts and not mode:  # Its notes are no example of how to talk.
                self.dialogue.put(Message(role="assistant", content="，".join(response_parts)))
        if mode:
            try:
                if isinstance(mode, chess.Step):
                    self._reply_chess(mode, current_sentence_id, inside=True)
                else:
                    self._reply_humor(mode.move, current_sentence_id, "", speaker, mode, inside=True)
            except Exception as exc:  # Nothing was said yet, and the turn still needs its end.
                self.logger.bind(tag=TAG).warning(f"Mode not started ({type(exc).__name__})")
                self.tts.tts_one_sentence(self, ContentType.TEXT, content_detail=kids_entry.FAILED, sentence_id=current_sentence_id)

        if need_llm_tools:
            if self._turn_cancelled(current_sentence_id):
                return
            all_tool_calls = [
                {
                    "id": tool_call_data["id"],
                    "function": {
                        "arguments": (
                            "{}"
                            if tool_call_data["arguments"] == ""
                            else tool_call_data["arguments"]
                        ),
                        "name": tool_call_data["name"],
                    },
                    "type": "function",
                    "index": idx,
                }
                for idx, (_, tool_call_data) in enumerate(need_llm_tools)
            ]
            self.dialogue.put(Message(role="assistant", tool_calls=voiceid.output(self, all_tool_calls)))

            for result, tool_call_data in need_llm_tools:
                text = voiceid.output(self, result.result)
                if text is not None and len(text) > 0:
                    self.dialogue.put(
                        Message(
                            role="tool",
                            tool_call_id=(
                                str(uuid.uuid4())
                                if tool_call_data["id"] is None
                                else tool_call_data["id"]
                            ),
                            content=text,
                        )
                    )

            self.chat(
                None, depth=depth + 1, speaker=speaker,
                current_sentence_id=current_sentence_id,
            )

    def _report_worker(self):
        """聊天记录上报工作线程"""
        while not self.stop_event.is_set():
            try:
                # 从队列获取数据，设置超时以便定期检查停止事件
                item = self.report_queue.get(timeout=1)
                if item is None:  # 检测毒丸对象
                    break
                try:
                    # 检查线程池状态
                    if self.executor is None:
                        continue
                    # 提交任务到线程池
                    self.executor.submit(self._process_report, *item)
                except Exception as e:
                    self.logger.bind(tag=TAG).error(f"聊天记录上报线程异常: {e}")
            except queue.Empty:
                continue
            except Exception as e:
                self.logger.bind(tag=TAG).error(f"聊天记录上报工作线程异常: {e}")

        self.logger.bind(tag=TAG).info("聊天记录上报线程已退出")

    def _process_report(self, type, text, audio_data, report_time):
        """处理上报任务"""
        try:
            # 执行异步上报（在事件循环中运行）
            asyncio.run(report(self, type, text, audio_data, report_time))
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"上报处理异常: {e}")
        finally:
            # 标记任务完成
            self.report_queue.task_done()

    def clearSpeakStatus(self):
        self.client_is_speaking = False
        self.logger.bind(tag=TAG).debug(f"清除服务端讲话状态")

    async def close(self, ws=None):
        """资源清理方法"""
        with self._turn_lock:
            self._humor_closed = True
            self.drop_pending()
            self.kids_question = None
            self.active_riddle = self.last_humor = self.kids_left = self.kids_group = self.kids_board = None
        if unask := kids_boards.unask(self):
            kids_boards.publish(self, unask)
        thinking_filler.cancel(self)  # ai-robot
        kids_routines.leaving(self)
        occasions.cut(self)
        thread_adapter.leave(self)
        lesson.finish(self)
        chess_board.gone(self)
        consent.end(self)
        voiceid.disconnect(self)
        try:
            # 清理 VAD 连接资源
            if (
                    hasattr(self, "vad")
                    and self.vad
                    and hasattr(self.vad, "release_conn_resources")
            ):
                self.vad.release_conn_resources(self)

            # 清理opus解码器
            if hasattr(self, "_connection_opus_decoder"):
                try:
                    delattr(self, "_connection_opus_decoder")
                except Exception:
                    pass

            # 清理音频缓冲区
            if hasattr(self, "audio_buffer"):
                self.audio_buffer.clear()

            # 取消超时任务
            if self.timeout_task and not self.timeout_task.done():
                self.timeout_task.cancel()
                try:
                    await self.timeout_task
                except asyncio.CancelledError:
                    pass
                self.timeout_task = None

            # 取消AEC缓存清理任务
            if hasattr(self, "_aec_cache_cleanup_task") and self._aec_cache_cleanup_task and not self._aec_cache_cleanup_task.done():
                self._aec_cache_cleanup_task.cancel()
                try:
                    await self._aec_cache_cleanup_task
                except asyncio.CancelledError:
                    pass
                self._aec_cache_cleanup_task = None

            # 清理AEC缓存
            if hasattr(self, "aec_audio_cache"):
                self.aec_audio_cache.clear()
                self.aec_audio_cache_time.clear()

            # 清理工具处理器资源
            if hasattr(self, "func_handler") and self.func_handler:
                try:
                    await self.func_handler.cleanup()
                except Exception as cleanup_error:
                    self.logger.bind(tag=TAG).error(
                        f"清理工具处理器时出错: {cleanup_error}"
                    )

            # 触发停止事件
            if self.stop_event:
                self.stop_event.set()

            # 清空任务队列
            self.clear_queues()

            # 关闭WebSocket连接
            try:
                if ws:
                    # 安全地检查WebSocket状态并关闭
                    try:
                        if hasattr(ws, "closed") and not ws.closed:
                            await ws.close()
                        elif hasattr(ws, "state") and ws.state.name != "CLOSED":
                            await ws.close()
                        else:
                            # 如果没有closed属性，直接尝试关闭
                            await ws.close()
                    except Exception:
                        # 如果关闭失败，忽略错误
                        pass
                elif self.websocket:
                    try:
                        if (
                                hasattr(self.websocket, "closed")
                                and not self.websocket.closed
                        ):
                            await self.websocket.close()
                        elif (
                                hasattr(self.websocket, "state")
                                and self.websocket.state.name != "CLOSED"
                        ):
                            await self.websocket.close()
                        else:
                            # 如果没有closed属性，直接尝试关闭
                            await self.websocket.close()
                    except Exception:
                        # 如果关闭失败，忽略错误
                        pass
            except Exception as ws_error:
                self.logger.bind(tag=TAG).error(f"关闭WebSocket连接时出错: {ws_error}")

            if self.tts:
                await self.tts.close()
            if self.asr:
                await self.asr.close()
            barge_in.close(self)  # ai-robot

            # 最后关闭线程池（避免阻塞）
            if self.executor:
                try:
                    self.executor.shutdown(wait=False)
                except Exception as executor_error:
                    self.logger.bind(tag=TAG).error(
                        f"关闭线程池时出错: {executor_error}"
                    )
                self.executor = None
            self.logger.bind(tag=TAG).info("连接资源已释放")
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"关闭连接时出错: {e}")
        finally:
            # 确保停止事件被设置
            if self.stop_event:
                self.stop_event.set()

    def clear_queues(self):
        """清空所有任务队列"""
        if self.tts:
            self.logger.bind(tag=TAG).debug(
                f"开始清理: TTS队列大小={self.tts.tts_text_queue.qsize()}, 音频队列大小={self.tts.tts_audio_queue.qsize()}"
            )

            # 使用非阻塞方式清空队列
            for q in [
                self.tts.tts_text_queue,
                self.tts.tts_audio_queue,
                self.report_queue,
            ]:
                if not q:
                    continue
                while True:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break

            # 重置音频流控器（取消后台任务并清空队列）
            if hasattr(self, "audio_rate_controller") and self.audio_rate_controller:
                self.audio_rate_controller.reset()
                self.logger.bind(tag=TAG).debug("已重置音频流控器")

            self.logger.bind(tag=TAG).debug(
                f"清理结束: TTS队列大小={self.tts.tts_text_queue.qsize()}, 音频队列大小={self.tts.tts_audio_queue.qsize()}"
            )

    def reset_audio_states(self):
        """
        重置所有音频相关状态(VAD + ASR)
        """
        # Reset VAD states
        self.client_audio_buffer.clear()
        self.client_have_voice = False
        self.client_voice_stop = False
        self.client_voice_window.clear()
        self.last_is_voice = False
        self.vad_last_voice_time = 0.0

        if voiceid.enabled(self):
            self.voice_tracker = None
        # Clear ASR buffers
        self.asr_audio.clear()

        self.logger.bind(tag=TAG).debug("All audio states reset.")

    def chat_and_close(self, text):
        """Chat with the user and then close the connection"""
        try:
            # Use the existing chat method
            self.chat(text)

            # After chat is complete, close the connection
            self.close_after_chat = True
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"Chat and close error: {str(e)}")

    async def _check_timeout(self):
        """检查连接超时"""
        try:
            while not self.stop_event.is_set():
                last_activity_time = self.last_activity_time
                if self.need_bind:
                    last_activity_time = self.first_activity_time

                # 检查是否超时（只有在时间戳已初始化的情况下）
                if last_activity_time > 0.0:
                    current_time = time.time() * 1000
                    if current_time - last_activity_time > self.timeout_seconds * 1000:
                        if not self.stop_event.is_set():
                            self.logger.bind(tag=TAG).info("连接超时，准备关闭")
                            # 设置停止事件，防止重复处理
                            self.stop_event.set()
                            # 使用 try-except 包装关闭操作，确保不会因为异常而阻塞
                            try:
                                await self.close(self.websocket)
                            except Exception as close_error:
                                self.logger.bind(tag=TAG).error(
                                    f"超时关闭连接时出错: {close_error}"
                                )
                        break
                # 每10秒检查一次，避免过于频繁
                await asyncio.sleep(10)
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"超时检查任务出错: {e}")
        finally:
            self.logger.bind(tag=TAG).info("超时检查任务已退出")

    async def _check_aec_cache_expiry(self):
        """定期清理过期的AEC缓存"""
        try:
            while not self.stop_event.is_set():
                if hasattr(self, "aec_audio_cache") and self.aec_audio_cache:
                    current_time = time.time()
                    expired_keys = [
                        ts for ts, cache_time in list(self.aec_audio_cache_time.items())
                        if current_time - cache_time > 120  # 2分钟过期
                    ]
                    for ts in expired_keys:
                        self.aec_audio_cache.pop(ts, None)
                        self.aec_audio_cache_time.pop(ts, None)
                    if expired_keys:
                        self.logger.bind(tag=TAG).debug(f"[AEC] 清理过期缓存 {len(expired_keys)} 条")
                # 每30秒检查一次
                await asyncio.sleep(30)
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"AEC缓存清理任务出错: {e}")

    @staticmethod
    def _extract_direct_answer_response(arguments_str, filter_tags=False):
        """从 direct_answer 的参数中提取 response 值。
        优先使用 json.loads 标准解析，流式阶段 fallback 到字符串提取。
        """
        if not arguments_str:
            return ""
        # 优先尝试标准 JSON 解析（适用于完整且格式正确的 JSON）
        try:
            data = json.loads(arguments_str)
            if isinstance(data, dict) and "response" in data:
                return voiceid.clean(data["response"]) if filter_tags else data["response"]
        except (json.JSONDecodeError, TypeError):
            pass
        # Fallback：流式阶段 JSON 可能不完整，使用字符串提取
        marker = '"response": "'
        idx = arguments_str.find(marker)
        if idx < 0:
            marker = '"response":"'
            idx = arguments_str.find(marker)
        if idx < 0:
            return ""
        start = idx + len(marker)
        raw = arguments_str[start:]
        # 去掉末尾的 JSON 闭合符号（如果已完整）
        if raw.endswith('"}'):
            raw = raw[:-2]
        elif raw.endswith('"'):
            raw = raw[:-1]
        if filter_tags:
            # Decode the entire cumulative prefix before measuring or emitting it.
            # A dangling backslash or partial Unicode escape must not advance _da_sent.
            try:
                return voiceid.clean(json.loads('"' + raw + '"'))
            except ValueError:
                return ""
        # 处理 JSON 转义
        raw = raw.replace('\\"', '"').replace('\\n', '\n').replace('\\\\', '\\')
        return raw

    @staticmethod
    def _clean_response_garbage(text):
        """清理 response 中可能泄漏的 JSON 闭合符号。
        模型有时会在 response 内容中生成 JSON 闭合字符（如 ）"}} 或 '})，
        这些不是故事内容的一部分，需要去除。
        """
        if not text:
            return text
        # 清理独立一行的 JSON 闭合垃圾（如 ）"}}  '}}  "}}  }}  } ）
        _garbage_chars = frozenset('")\'}）')
        lines = text.split('\n')
        cleaned = []
        for line in lines:
            stripped = line.strip()
            if stripped and len(stripped) <= 8 and all(c in _garbage_chars for c in stripped):
                continue
            cleaned.append(line)
        result = '\n'.join(cleaned)
        # 清理末尾残留的 JSON 闭合符号
        result = re.sub(r'["\'}\]]+$', '', result.rstrip()).rstrip()
        return result

    def _note_players(self, tool_calls, sid):
        """Before any tool runs: with several players in start_mode, family_memory in the same answer stores none of them (kids_entry.only_to_play)."""
        for call in tool_calls:
            if call["name"] != "start_mode":
                continue
            try:
                players = kids_group.players(json.loads(call.get("arguments") or "{}").get("players"))
            except (ValueError, AttributeError):
                continue
            if len(players) > 1 or players and kids_group.current(self):
                self.kids_players_sid = sid

    def _merge_tool_calls(self, tool_calls_list, tools_call):
        """合并工具调用列表

        Args:
            tool_calls_list: 已收集的工具调用列表
            tools_call: 新的工具调用
        """
        for tool_call in tools_call:
            tool_index = getattr(tool_call, "index", None)
            if tool_index is None:
                if tool_call.function.name:
                    # 有 function_name，说明是新的工具调用
                    tool_index = len(tool_calls_list)
                else:
                    tool_index = len(tool_calls_list) - 1 if tool_calls_list else 0

            # 确保列表有足够的位置
            if tool_index >= len(tool_calls_list):
                tool_calls_list.append({"id": "", "name": "", "arguments": ""})

            # 更新工具调用信息
            if tool_call.id:
                tool_calls_list[tool_index]["id"] = tool_call.id
            if tool_call.function.name:
                tool_calls_list[tool_index]["name"] = tool_call.function.name
            if tool_call.function.arguments:
                tool_calls_list[tool_index]["arguments"] += tool_call.function.arguments
