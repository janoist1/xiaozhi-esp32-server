import json
from core.agent_policy import isolated
import uuid
import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler
from core import voiceid
from core.utils import humor, turn_record  # ai-robot: local turn observation
from core.utils.dialogue import Message
from core.utils.exit_phrases import is_exit_phrase, is_greeting_only
from core.providers.tts.dto.dto import ContentType
from core.handle.helloHandle import checkWakeupWords
from plugins_func.register import Action, ActionResponse
from core.handle.sendAudioHandle import send_stt_message
from core.handle.reportHandle import enqueue_tool_report
from core.utils.util import remove_punctuation_and_length
from core.providers.tts.dto.dto import TTSMessageDTO, SentenceType

TAG = __name__


async def handle_user_intent(conn: "ConnectionHandler", text, speaker=None):
    # 预处理输入文本，处理可能的JSON格式
    try:
        if text.strip().startswith("{") and text.strip().endswith("}"):
            parsed_data = json.loads(text)
            if isinstance(parsed_data, dict) and "content" in parsed_data:
                text = parsed_data["content"]  # 提取content用于意图分析
                conn.current_speaker = parsed_data.get("speaker")  # 保留说话人信息
    except (json.JSONDecodeError, TypeError):
        pass

    # Match Hungarian before remove_punctuation_and_length removes word boundaries.
    if (
        conn.config.get("exit_phrase_fallback", True)
        and is_exit_phrase(text)
        and not (is_greeting_only(text) and not _has_user_turn(conn))
    ):
        conn.logger.bind(tag=TAG).info(f"Hungarian exit request: {text}")
        await send_stt_message(conn, text)
        conn.dialogue.put(Message(role="user", content=voiceid.user_message(conn, text, speaker)))
        conn.sentence_id = uuid.uuid4().hex
        conn.client_abort = False
        conn.close_after_chat = True
        turn_record.begin(conn, conn.sentence_id, text, speaker=speaker)  # ai-robot: Hungarian farewell
        speak_txt(conn, "Rendben, pihenek. Szólj, ha kellek!")
        return True

    # 检查是否有明确的退出命令
    _, filtered_text = remove_punctuation_and_length(text)
    if await check_direct_exit(conn, filtered_text, speaker):
        return True

    # 检查是否是唤醒词
    if await checkWakeupWords(conn, filtered_text, speaker=speaker):
        return True

    # Let chat() own playback for riddle moves, before any intent model or cache.
    if conn.intent_type == "function_call" or humor.current_move(conn, text).action != "ordinary":
        return False
    # 使用LLM进行意图分析
    intent_result = await analyze_intent_with_llm(conn, text)
    if not intent_result:
        return False
    # 会话开始时生成sentence_id
    conn.sentence_id = str(uuid.uuid4().hex)
    # 处理各种意图
    return await process_intent_result(conn, intent_result, text, speaker=speaker)


def _has_user_turn(conn: "ConnectionHandler") -> bool:
    messages = getattr(conn.dialogue, "dialogue", None)
    if not isinstance(messages, list):
        return False
    return any(getattr(m, "role", None) == "user" for m in messages)


async def check_direct_exit(conn: "ConnectionHandler", text, speaker=None):
    """检查是否有明确的退出命令"""
    _, text = remove_punctuation_and_length(text)
    cmd_exit = conn.cmd_exit
    for cmd in cmd_exit:
        if text == cmd:
            conn.logger.bind(tag=TAG).info(f"识别到明确的退出命令: {text}")
            await send_stt_message(conn, text)
            turn_record.begin(conn, conn.sentence_id, text, speaker=speaker)  # ai-robot: silent exit
            turn_record.finish(conn)
            await conn.close()
            return True
    return False


async def analyze_intent_with_llm(conn: "ConnectionHandler", text):
    """使用LLM分析用户意图"""
    if not hasattr(conn, "intent") or not conn.intent:
        conn.logger.bind(tag=TAG).warning("意图识别服务未初始化")
        return None

    # 对话历史记录
    dialogue = conn.dialogue
    try:
        intent_result = await conn.intent.detect_intent(conn, dialogue.dialogue, text)
        return intent_result
    except Exception as e:
        conn.logger.bind(tag=TAG).error(f"意图识别失败: {str(e)}")

    return None


async def process_intent_result(
    conn: "ConnectionHandler", intent_result, original_text, speaker=None
):
    """处理意图识别结果"""
    try:
        # 尝试将结果解析为JSON
        intent_data = json.loads(intent_result)

        # 检查是否有function_call
        if "function_call" in intent_data:
            # 直接从意图识别获取了function_call
            conn.logger.bind(tag=TAG).debug(
                f"检测到function_call格式的意图结果: {intent_data['function_call']['name']}"
            )
            function_name = intent_data["function_call"]["name"]
            if isolated(conn) and not conn.func_handler.has_tool(function_name):
                return False
            if function_name == "continue_chat":
                return False
            is_humor = function_name in humor.HUMOR_TOOLS
            if is_humor and function_name not in humor.turn_tools(conn, original_text):
                return False
            conn.active_riddle = conn.last_humor = None

            if function_name == "result_for_context":
                await send_stt_message(conn, original_text)
                conn.client_abort = False

                turn_record.begin(conn, conn.sentence_id, original_text, speaker=speaker)  # ai-robot: context answer

                def process_context_result():
                    conn.dialogue.put(Message(role="user", content=voiceid.user_message(conn, original_text, speaker)))

                    from core.utils.current_time import get_current_time_info

                    current_time, today_date, today_weekday, lunar_date = (
                        get_current_time_info()
                    )

                    # 构建带上下文的基础提示
                    context_prompt = f"""当前时间：{current_time}
                                        今天日期：{today_date} ({today_weekday})
                                        今天农历：{lunar_date}

                                        请根据以上信息回答用户的问题：{original_text}"""

                    # 使用异步调用避免阻塞事件循环，影响其他设备的音频播放
                    try:
                        response = asyncio.run_coroutine_threadsafe(
                            conn.intent.replyResult(context_prompt, original_text),
                            conn.loop,
                        ).result()
                    except Exception as e:
                        conn.logger.bind(tag=TAG).error(f"LLM生成回复失败: {e}")
                        response = None
                    if response:
                        speak_txt(conn, response)

                conn.executor.submit(process_context_result)
                return True

            function_args = {}
            if "arguments" in intent_data["function_call"]:
                function_args = intent_data["function_call"]["arguments"]
                if function_args is None:
                    function_args = {}
            # 确保参数是字符串格式的JSON
            if isinstance(function_args, dict):
                function_args = json.dumps(function_args)

            function_call_data = {
                "name": function_name,
                "id": str(uuid.uuid4().hex),
                "arguments": function_args,
            }

            playback_id = conn.sentence_id if is_humor else None
            if is_humor:
                conn.client_abort = False
            await send_stt_message(conn, original_text)
            if not is_humor:
                conn.client_abort = False
            elif conn.client_abort or conn.sentence_id != playback_id:
                return True

            # 准备工具调用参数
            tool_input = {}
            if function_args:
                if isinstance(function_args, str):
                    tool_input = json.loads(function_args) if function_args else {}
                elif isinstance(function_args, dict):
                    tool_input = function_args

            # 上报工具调用
            tool_input = voiceid.output(conn, tool_input)
            enqueue_tool_report(conn, function_name, tool_input)
            # ai-robot: legacy intent-based tool calls also bypass chat().
            sid = conn.sentence_id
            turn_record.begin(conn, sid, original_text, speaker=speaker)
            call = turn_record.tool_start(conn, sid, function_call_data, tool_input)

            # 使用executor执行函数调用和结果处理
            def process_function_call():
                if is_humor and (conn.client_abort or conn.sentence_id != sid):
                    return
                conn.dialogue.put(Message(role="user", content=voiceid.user_message(conn, original_text, speaker)))
                
                # 工具调用超时时间
                tool_call_timeout = int(conn.config.get("tool_call_timeout", 30))
                # 使用统一工具处理器处理所有工具调用
                try:
                    result = asyncio.run_coroutine_threadsafe(
                        conn.func_handler.handle_llm_function_call(
                            conn, function_call_data, speaker=speaker
                        ),
                        conn.loop,
                    ).result(timeout=tool_call_timeout)
                except Exception as e:
                    conn.logger.bind(tag=TAG).error(f"工具调用失败: {e}")
                    result = ActionResponse(
                        action=Action.ERROR, result="工具调用超时，请一会再试下哈", response="工具调用超时，请一会再试下哈"
                    )

                # 上报工具调用结果
                if result:
                    commit = getattr(result, "commit", None)
                    if is_humor and commit and not conn._commit_humor(sid, commit):
                        return
                    # ai-robot: associate result with the originating turn
                    turn_record.tool_end(conn, sid, call, result.result or result.response,
                                         result.action in (Action.NOTFOUND, Action.ERROR))
                    report = voiceid.output(conn, str(result.result)) if result.result else None
                    enqueue_tool_report(conn, function_name, tool_input, report, report_tool_call=False)

                    if result.action == Action.RESPONSE:  # 直接回复前端
                        text = result.response
                        if text is not None:
                            speak_txt(conn, text, playback_id)
                    elif result.action == Action.REQLLM:  # 调用函数后再请求llm生成回复
                        text = voiceid.output(conn, result.result)
                        conn.dialogue.put(Message(role="tool", content=text))
                        fallback = humor.spoken_fallback(function_name, result)
                        options = {"raise_on_error": True} if fallback else {}
                        # 使用异步调用避免阻塞事件循环，影响其他设备的音频播放
                        try:
                            llm_result = asyncio.run_coroutine_threadsafe(
                                conn.intent.replyResult(text, original_text, **options),
                                conn.loop,
                            ).result()
                        except Exception as e:
                            conn.logger.bind(tag=TAG).error(f"LLM生成回复失败: {e}")
                            llm_result = None
                        if llm_result is None or (fallback and not llm_result.strip()):
                            llm_result = fallback or text
                        speak_txt(conn, llm_result, playback_id)
                    elif (
                        result.action == Action.NOTFOUND
                        or result.action == Action.ERROR
                    ):
                        text = result.response if result.response else result.result
                        if text is not None:
                            speak_txt(conn, text, playback_id)
                    elif function_name != "play_music":
                        # For backward compatibility with original code
                        # 获取当前最新的文本索引
                        text = result.response
                        if text is None:
                            text = result.result
                        if text is not None:
                            speak_txt(conn, text, playback_id)

            # 将函数执行放在线程池中
            conn.executor.submit(process_function_call)
            return True
        return False
    except json.JSONDecodeError as e:
        conn.logger.bind(tag=TAG).error(f"处理意图结果时出错: {e}")
        return False


def speak_txt(conn: "ConnectionHandler", text, sid=None):
    playback = {"sentence_id": sid} if sid is not None else {}
    if sid is not None and (conn.client_abort or conn.sentence_id != sid):
        return
    text = voiceid.output(conn, text)
    # 记录文本到 sentence_id 映射
    conn.tts.store_tts_text(sid or conn.sentence_id, text)

    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sid or conn.sentence_id,
            sentence_type=SentenceType.FIRST,
            content_type=ContentType.ACTION,
        )
    )
    conn.tts.tts_one_sentence(conn, ContentType.TEXT, content_detail=text, **playback)
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sid or conn.sentence_id,
            sentence_type=SentenceType.LAST,
            content_type=ContentType.ACTION,
        )
    )
    conn.dialogue.put(Message(role="assistant", content=text))
