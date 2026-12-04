import requests
import json
import uuid
import os
import time
import logging
import re
import threading

# 获取 logger（配置在 streamlit_app.py 入口统一处理）
logger = logging.getLogger(__name__)

# Configuration File Path
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "api_config.json")

# 各 Type 的默认可覆盖请求参数模板
TYPE_DEFAULTS = {
    "bundle": {
        "request_params": {
            "config": {
                "struc_properties_filter": [
                    "meta.semantic_info.intent",
                    "data.bundle_list"
                ]
            }
        }
    },
    "skills": {
        "request_params": {
            "stream_mode": "MESSAGES",
            "anchor": "",
            "mobile_no": "13112748887"
        }
    },
    "flight": {
        "request_params": {
            "line_of_business": "dev_lob",
            "additionalProp1": {}
        }
    },
    "limo": {
        "request_params": {
            "config": {
                "struc_properties_filter": [
                    "meta.semantic_info.flight_no",
                    "meta.semantic_info.flight_date",
                    "meta.semantic_info.service_type",
                    "meta.semantic_info.address_keywords",
                    "meta.semantic_info.service_time",
                    "meta.semantic_info.arrival_time",
                    "meta.semantic_info.airport_code",
                    "meta.semantic_info.adult",
                    "meta.semantic_info.child",
                    "meta.semantic_info.luggage",
                    "data.flight_info",
                    "data.car_info",
                    "data.address_info"
                ]
            }
        }
    },
    "dify": {
        "request_params": {
            "inputs": {},
            "response_mode": "streaming"
        }
    },
    "dify_workflow": {
        "request_params": {
            "inputs": {},
            "response_mode": "streaming",
            "files": []
        }
    },
    "agent_qa": {
        "request_params": {
            "lob": "dc"
        }
    },
    "hotel": {
        "request_params": {
            "ex": {
                "max_results": 5,
                "use_ai_description": False,
                "use_ai_commentary": True,
                "previous_params": {},
                "semantic_info": {
                    "lang": "zh-CN",
                    "userMessage": "",
                    "destination": "",
                    "cityCode": "",
                    "hotelName": "",
                    "checkInDate": "",
                    "checkOutDate": "",
                    "adultNum": 1,
                    "childNum": 0,
                    "childAgeList": [],
                    "roomNum": 1,
                    "hotelBrandName": "",
                    "hotelFacilityList": [],
                    "hotelRoomeFacilityList": [],
                    "hotelStarCode": "",
                    "hotelTypeCode": "",
                    "sortList": []
                },
                "ambiguous_fields": [],
                "missing_fields": []
            }
        }
    },
    "ai_engineering": {
        "request_params": {
            "lob": "ata"
        }
    },
    "translation": {
        "request_params": {
            "config": {
                "translate_config": {
                    "sys_lang": "pt-BR"
                }
            }
        }
    },
    "trip_planner": {
        "request_params": {
            "user_id": "123",
            "session_id": "151",
            "lob": "dc",
            "extra_args": {
                "trace_id": "123",
                "language": "",
                "api_token": ""
            }
        }
    },
    "fitness": {
        "request_params": {
            "lob": "dc"
        }
    },
    "flight_agent": {
        "request_params": {
            "lob": "DC",
            "extra_args": {
                "additionalProp1": {}
            }
        }
    },
    "esim_agent": {
        "request_params": {
            "lob": "dc",
            "extra_args": {}
        }
    },
    "faq_zzairport": {
        "request_params": {
            "stream_mode": "MESSAGES",
            "anchor": "",
            "location": "",
            "mobile_no": "",
            "decision": "",
            "air_ticket_image_url": ""
        }
    },
    "dc_qa": {
        "request_params": {}
    },
    "portal_im": {
        "request_params": {
            "channel": "JUPITA",
            "source": "",
            "lang": "en-US",
            "currency": "BRL",
            "lob": ""
        }
    }
}


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并字典，override 优先"""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def merge_config_with_defaults(config: dict) -> dict:
    """将配置行与 Type 默认模板合并，配置值优先"""
    api_type = config.get("type", "bundle")
    defaults = TYPE_DEFAULTS.get(api_type, {})

    merged = {}
    # URL: 配置有值则用配置
    merged["url"] = config.get("url") or ""
    # Token: "None" 字符串视为空值
    token = config.get("token") or ""
    if token == "None":
        token = ""
    merged["token"] = token
    # Request Params: 深合并，配置层覆盖默认层
    default_params = defaults.get("request_params", {})
    config_params = config.get("request_params") or {}
    merged["request_params"] = deep_merge(default_params, config_params)

    return merged

def load_api_configs():
    """Load API configurations: DB first, JSON fallback"""
    # 优先从数据库加载
    try:
        from app.services.api_config_service import ApiConfigService
        service = ApiConfigService()
        configs = service.get_all()
        if configs:
            logger.debug(f"load_api_configs() 从 DB 加载 {len(configs)} 个API配置")
            return configs
    except Exception as e:
        logger.warning(f"load_api_configs() DB 读取失败，回退 JSON: {e}")

    # 回退到 JSON 文件
    logger.debug(f"load_api_configs() 回退 JSON, CONFIG_FILE={CONFIG_FILE}")
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config = json.load(f)
                logger.debug(f"load_api_configs() 从 JSON 加载 {len(config)} 个API配置")
                return config
        except Exception as e:
            logger.error(f"Error loading API config: {e}")
            return {}
    logger.warning(f"配置文件不存在: {CONFIG_FILE}")
    return {}

def get_bundle_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Bundle API client with session support"""
    # Generate IDs if not provided
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    payload = {
        "message": message,
        "thread_id": session_id,
        "user_id": user_id,
    }
    if extra_params:
        payload.update(extra_params)
    
    headers = {
        "Content-Type": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[Bundle] URL: {url}", flush=True)
    print(f"[Bundle] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Bundle] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True)
        response.raise_for_status()
        
        full_response_text = ""
        raw_chunks = []  # 收集完整原始响应
        bundle_list = None  # 收集 bundle_list
        ttft = 0.0
        got_first_token = False
        ai_content = None  # 保存 AI 回复内容
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))  # 保存原始数据
                        
                        # 提取 AI 回复内容
                        if data.get("type") == "message":
                            content_obj = data.get("content", {})
                            if isinstance(content_obj, dict) and content_obj.get("type") == "ai":
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                ai_content = content_obj.get("content")
                        
                        # 提取 bundle_list
                        if data.get("type") == "done":
                            data_obj = data.get("data", {})
                            if data_obj.get("bundle_list"):
                                bundle_list = data_obj.get("bundle_list")
                                
                        if data.get("type") == "token":
                             if not got_first_token:
                                 ttft = time.time() - start_time
                                 got_first_token = True
                             full_response_text += data.get("content", "")

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        # 构建返回结果
        result_content = ai_content if ai_content else full_response_text
        if result_content:
            # 提取 bundle_list 到 inform_base (tools)
            inform_base_data = ""
            if bundle_list:
                try:
                    inform_base_data = json.dumps(bundle_list, ensure_ascii=False, indent=2)
                except Exception:
                    inform_base_data = str(bundle_list)
            
            result_obj = {
                "result": result_content,
                "thinking": "",
                "inform_base": inform_base_data,
                "raw": "\n".join(raw_chunks),
                "ttft": ttft
            }
            return json.dumps(result_obj, ensure_ascii=False)
            
        return json.dumps({"result": "Error: No response content found.", "raw": "\n".join(raw_chunks), "ttft": 0.0}, ensure_ascii=False)

    except Exception as e:
        print(f"Error calling Bundle API: {e}")
        return f"Error: {e}"





def get_skills_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Skills API client"""
    # Generate IDs if not provided
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    payload = {
        "session_id": session_id,
        "message": message,
    }
    if extra_params:
        payload.update(extra_params)
    
    headers = {
        "Content-Type": "application/json",
        "accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[Skills] URL: {url}", flush=True)
    print(f"[Skills] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Skills] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        # TIMEOUT ADDED: 600s to prevent hanging
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        response.raise_for_status()
        
        final_answer = ""
        thinking_process = []
        inform_base_process = []
        raw_chunks = []
        
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        # Parse based on message type
                        msg_type = data.get("type")
                        # Try to find content in common fields (text/content)
                        content = data.get("text") or data.get("content") or ""
                        
                        if msg_type == "reasoning":
                            # Accumulate thinking
                            if content:
                                thinking_process.append(content)
                        elif msg_type == "tools":
                             # Handle tools event for inform base
                             # User mentioned: "type":"tools","event":"load_skills"
                             # You might want to capture the whole data or specific fields
                             if content:
                                 inform_base_process.append(f"[Tool] {content}")
                             else:
                                 # If content is empty or structure is different
                                 # Dump the whole data for tools
                                 inform_base_process.append(json.dumps(data, ensure_ascii=False))

                        elif msg_type == "text":
                            if data.get("agent") == "tools":
                                # Tool output goes to INFORM BASE
                                if content:
                                    inform_base_process.append(content)
                            else:
                                # Regular text goes to FINAL ANSWER
                                if content:
                                    if not got_first_token:
                                        ttft = time.time() - start_time
                                        got_first_token = True
                                    final_answer += content
                        else:
                             # Fallback or other events
                             pass

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
        
        # Combine thinking
        thinking_str = "".join(thinking_process)
        inform_base_str = "\n".join(inform_base_process)
        raw_full_str = "\n".join(raw_chunks)
        
        # Fallback if empty
        if not final_answer:
            if thinking_str:
                final_answer = "Refers to thinking process for details."
            elif raw_chunks:
                final_answer = "Raw data captured (parsing failed). See Thinking Process."
            else:
                 final_answer = "Error: No response content found."

        # Add raw chunks to thinking for debug
        full_debug_log = thinking_str
        
        return json.dumps({
            "result": final_answer, 
            "thinking": full_debug_log,
            "inform_base": inform_base_str,
            "raw": raw_full_str,
            "ttft": ttft
        }, ensure_ascii=False)

    except Exception as e:
        print(f"Error calling Skills API: {e}")
        return f"Error: {e}"


def get_flight_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Flight API client"""
    # Generate IDs if not provided
    if user_id is None:
        user_id = "12345"
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    payload = {
        "query": message,
        "user_id": user_id,
        "thread_id": session_id,
    }
    if extra_params:
        payload.update(extra_params)
    
    headers = {
        "Content-Type": "application/json",
        "accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[Flight] URL: {url}", flush=True)
    print(f"[Flight] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Flight] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, timeout=600)
        
        if not response.ok:
            print(f"API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        data = response.json()
        ttft = time.time() - start_time # No stream, so ttft equals latency
        
        # Extract according to user requirements
        actual_output = data.get("output_response", "")
        
        # 保存完整原始响应
        raw_data = json.dumps(data, ensure_ascii=False, indent=2)
            
        return json.dumps({
            "result": actual_output, 
            "thinking": "", 
            "inform_base": "",
            "raw": raw_data,
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: API Request Timed Out (600s)"
    except Exception as e:
        print(f"Error calling Flight API: {e}")
        return f"Error: {str(e)}"

def get_limo_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Limo streaming API client"""
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    payload = {
        "message": message,
        "thread_id": session_id,
        "user_id": user_id,
    }
    if extra_params:
        payload.update(extra_params)
    
    headers = {
        "Content-Type": "application/json",
        "accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[Limo] URL: {url}", flush=True)
    print(f"[Limo] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Limo] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        final_answer = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))
                        
                        if data.get("type") == "token":
                            content = data.get("content", "")
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                                
                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
                        
        if not final_answer:
            final_answer = "Error: No token content found."
            
        return json.dumps({
            "result": final_answer, 
            "thinking": "",
            "inform_base": "",
            "raw": "\n".join(raw_chunks),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: API Request Timed Out (600s)"
    except Exception as e:
        print(f"Error calling Limo API: {e}")
        return f"Error: {str(e)}"

def get_dify_response(message: str, url: str, token: str = None, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Dify /v1/chat-messages streaming API client.
    
    Expects config with:
      url  : base_url up to /v1/chat-messages (e.g. http://192.168.25.247/v1/chat-messages)
      token: Bearer app token (e.g. app-xxxxx)
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    import re as _re
    _uuid_pattern = _re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', _re.IGNORECASE
    )
    conversation_id = session_id if session_id and _uuid_pattern.match(session_id) else ""

    payload = {
        "query": message,
        "conversation_id": conversation_id,
        "user": user_id,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "*/*",
        "Authorization": f"Bearer {token}" if token else "",
    }

    print("=" * 60, flush=True)
    print(f"[Dify] URL: {url}", flush=True)
    print(f"[Dify] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Dify] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            print(f"[Dify] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        final_answer = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False
        metadata = {}

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode("utf-8")
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        event = data.get("event", "")

                        if event == "message":
                            # Incremental answer token
                            chunk = data.get("answer", "")
                            if chunk:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += chunk

                        elif event == "message_end":
                            # Dify returns total usage and conversation_id here
                            metadata = {
                                "conversation_id": data.get("conversation_id", ""),
                                "usage": data.get("metadata", {}).get("usage", {}),
                            }

                        elif event == "error":
                            err_msg = data.get("message", "Unknown Dify error")
                            return f"Error: Dify returned error event: {err_msg}"

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        if not final_answer:
            final_answer = "Error: No answer content found in Dify response."

        return json.dumps(
            {
                "result": final_answer,
                "thinking": "",
                "inform_base": json.dumps(metadata, ensure_ascii=False) if metadata else "",
                "raw": "\n".join(raw_chunks),
                "ttft": ttft,
            },
            ensure_ascii=False,
        )

    except requests.exceptions.Timeout:
        return "Error: Dify API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Dify] Error: {e}")
        return f"Error: {str(e)}"


def get_translation_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Translation 流式接口客户端
    
    响应解析规则：
    - type="done": 提取 data.translation_result 作为结果
    """
    # 使用 extra_params 作为基础 payload，只替换 query
    if extra_params:
        payload = extra_params.copy()
        payload["query"] = message  # 只替换 query 为测试用例的 input
    else:
        payload = {"query": message}
    
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream"
    }

    print("=" * 60, flush=True)
    print(f"[Translation] URL: {url}", flush=True)
    print(f"[Translation] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Translation] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"[Translation] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        final_answer = ""
        raw_chunks = []
        translation_data = None
        
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        
                        if msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            translation_data = data.get("data", {})
                            final_answer = translation_data.get("translation_result", "")
                            break

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
        
        raw_full_str = "\n".join(raw_chunks)
        
        # 构建 inform_base 展示翻译元信息
        inform_base = ""
        if translation_data:
            inform_base = f"source_lang: {translation_data.get('source_lang', 'N/A')} → target_lang: {translation_data.get('target_lang', 'N/A')} | mode: {translation_data.get('mode', 'N/A')}"
        
        if not final_answer:
            if raw_chunks:
                final_answer = "Raw data captured (parsing failed). See Raw Data."
            else:
                final_answer = "Error: No response content found."

        return json.dumps({
            "result": final_answer, 
            "thinking": "",
            "inform_base": inform_base,
            "raw": raw_full_str,
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Translation API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Translation] Error: {e}")
        return f"Error: {e}"


def get_ai_engineering_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """AI Engineering (Supervisor) 流式接口客户端
    
    Payload 格式:
    {
        "query": "...",
        "user_id": "...",
        "session_id": "...",       # 用于 agent 内部区分上下文
        "lob": "ata",              # dc or ata
        "extra_args": {
            "trace_id": "default_trace",
            "api_token": ""
        }
    }
    
    响应解析规则：
    - type="content": 流式输出中
    - type="done": 流式结束，提取 content 作为 result
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    # 基础 payload（保证 user_id/session_id 一定有，多轮对话依赖此 session_id）
    payload = {
        "query": message,
        "user_id": user_id,
        "session_id": session_id,
        "lob": "ata",
        "extra_args": {
            "trace_id": "default_trace",
            "api_token": ""
        }
    }
    
    # 合并 extra_params（如 api_config.json 中配置的 lob 等会覆盖默认值）
    if extra_params:
        merged_extra = {k: v for k, v in extra_params.items() if k != "query"}
        # extra_args 做深合并
        if "extra_args" in merged_extra and isinstance(merged_extra["extra_args"], dict):
            payload["extra_args"] = {**payload["extra_args"], **merged_extra.pop("extra_args")}
        # 其它字段直接覆盖（如 lob）；user_id/session_id 不允许被 extra_params 覆盖以保证多轮上下文
        merged_extra.pop("user_id", None)
        merged_extra.pop("session_id", None)
        merged_extra.pop("thread_id", None)
        payload.update(merged_extra)
    
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream"
    }

    print("=" * 60, flush=True)
    print(f"[AI Engineering] URL: {url}", flush=True)
    print(f"[AI Engineering] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[AI Engineering] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"[AI Engineering] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        answer_parts = []
        thinking_parts = []
        raw_chunks = []
        
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")
                        is_thinking = bool(data.get("is_thinking", False))
                        
                        if msg_type == "content":
                            # 流式输出中：按 is_thinking 拆分到 thinking / answer
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                if is_thinking:
                                    thinking_parts.append(content)
                                else:
                                    answer_parts.append(content)
                                    
                        elif msg_type == "done":
                            # 流式结束：done 帧的 content 通常是整段最终答复（可能包含 thinking），
                            # 若已经通过 content 帧累积到 answer，则不覆盖，避免污染 thinking 拆分结果；
                            # 仅在完全没累到 answer 时用 done 的 content 兜底。
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content and not answer_parts:
                                answer_parts = [content]
                            break

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
        
        raw_full_str = "\n".join(raw_chunks)
        final_answer = "".join(answer_parts)
        thinking_text = "".join(thinking_parts)
        
        if not final_answer:
            if raw_chunks:
                final_answer = "Raw data captured (parsing failed). See Raw Data."
            else:
                final_answer = "Error: No response content found."

        return json.dumps({
            "result": final_answer, 
            "thinking": thinking_text,
            "inform_base": "",
            "raw": raw_full_str,
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: AI Engineering API Request Timed Out (600s)"
    except Exception as e:
        print(f"[AI Engineering] Error: {e}")
        return f"Error: {e}"


def get_entitlements_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Entitlements 流式接口客户端
    
    Payload 格式:
    {
        "query": "...",
        "user_id": "",
        "session_id": "",
        "lob": "",
        "extra_args": {
            "sass_user_id": "",
            "dpid": "xxx",
            "trace_id": 111
        }
    }
    
    响应解析规则：
    - type="token": 流式输出中
    - type="done": 流式结束，提取 content 作为 result
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    # 使用 extra_params 作为基础 payload，只替换 query
    if extra_params:
        payload = extra_params.copy()
        payload["query"] = message  # 只替换 query 为测试用例的 input
    else:
        # 默认 payload 结构
        payload = {
            "query": message,
            "user_id": user_id,
            "session_id": session_id,
            "lob": "",
            "extra_args": {
                "sass_user_id": "",
                "dpid": "",
                "trace_id": 111
            }
        }
    
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream"
    }

    print("=" * 60, flush=True)
    print(f"[Entitlements] URL: {url}", flush=True)
    print(f"[Entitlements] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Entitlements] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"[Entitlements] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        final_answer = ""
        raw_chunks = []
        inform_base_data = ""  # 存放 done 消息中的 data.user_equity_list
        
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")
                        
                        if msg_type == "token":
                            # 流式输出中
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                                    
                        elif msg_type == "done":
                            # 流式结束，提取最终内容
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content:
                                final_answer = content
                            # 提取 data.user_equity_list 到 inform_base
                            done_data = data.get("data") or {}
                            equity_list = done_data.get("user_equity_list")
                            if equity_list:
                                try:
                                    inform_base_data = json.dumps(equity_list, ensure_ascii=False, indent=2)
                                except Exception:
                                    inform_base_data = str(equity_list)
                            break

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
                else:
                    # 非 SSE 格式，尝试直接解析 JSON
                    try:
                        data = json.loads(decoded_line)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")
                        
                        if msg_type == "token":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                                    
                        elif msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content:
                                final_answer = content
                            # 提取 data.user_equity_list 到 inform_base
                            done_data = data.get("data") or {}
                            equity_list = done_data.get("user_equity_list")
                            if equity_list:
                                try:
                                    inform_base_data = json.dumps(equity_list, ensure_ascii=False, indent=2)
                                except Exception:
                                    inform_base_data = str(equity_list)
                            break
                    except json.JSONDecodeError:
                        raw_chunks.append(decoded_line)
                        continue
        
        raw_full_str = "\n".join(raw_chunks)
        
        if not final_answer:
            if raw_chunks:
                final_answer = "Raw data captured (parsing failed). See Raw Data."
            else:
                final_answer = "Error: No response content found."

        return json.dumps({
            "result": final_answer, 
            "thinking": "",
            "inform_base": inform_base_data,
            "raw": raw_full_str,
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Entitlements API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Entitlements] Error: {e}")
        return f"Error: {e}"


def get_trip_planner_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Trip Planner 接口客户端（支持 SSE 流式与直接 JSON 两种响应格式）

    Payload 格式:
    {
        "query": "...",
        "user_id": "123",
        "session_id": "151",
        "lob": "dc",
        "extra_args": {
            "trace_id": "123",
            "api_token": ""
        }
    }

    响应解析规则：
    - type="token": 流式输出中（忽略，等待 done）
    - type="done": 提取 data.summary_state.details 作为最终 result；
                   若 details 为空则回退到 content 字段
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]

    # 使用 extra_params 作为基础 payload，只替换 query
    if extra_params:
        payload = extra_params.copy()
        payload["query"] = message
        # 关键：外部传入的 session_id 优先（多轮对话依赖此字段保持会话）
        payload["session_id"] = session_id
        payload["user_id"] = user_id
    else:
        payload = {
            "query": message,
            "user_id": user_id,
            "session_id": session_id,
            "lob": "dc",
            "extra_args": {
                "trace_id": "",
                "language": "",
                "api_token": ""
            }
        }

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream"
    }

    print("=" * 60, flush=True)
    print(f"[TripPlanner] URL: {url}", flush=True)
    print(f"[TripPlanner] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[TripPlanner] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    def _extract_result(data: dict):
        """从 type=done 的数据块中提取最终结果"""
        data_obj = data.get("data") or {}
        summary = data_obj.get("summary_state") or {}
        details = summary.get("details", "") if isinstance(summary, dict) else ""
        if details and isinstance(details, str):
            return details
        content = data.get("content", "") or ""
        return content if isinstance(content, str) else str(content)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            error_body = response.content.decode("utf-8", errors="replace")
            print(f"[TripPlanner] API Error {response.status_code}: {error_body}", flush=True)
            return json.dumps({
                "result": f"❌ HTTP {response.status_code}: {error_body}",
                "thinking": "", "inform_base": "",
                "raw": error_body, "ttft": 0.0
            }, ensure_ascii=False)

        final_answer = ""
        raw_str = ""
        ttft = 0.0

        content_type = response.headers.get("Content-Type", "")
        is_sse = "text/event-stream" in content_type

        if is_sse:
            # ---- SSE 流式响应 ----
            raw_chunks = []
            got_first_token = False

            for line in response.iter_lines():
                if not line:
                    continue
                decoded_line = line.decode("utf-8") if isinstance(line, bytes) else str(line)
                if not isinstance(decoded_line, str):
                    continue

                json_str = decoded_line[6:] if decoded_line.startswith("data: ") else decoded_line
                if json_str.strip() == "[DONE]":
                    break

                try:
                    data = json.loads(json_str)
                    if not isinstance(data, dict):
                        continue
                    raw_chunks.append(json.dumps(data, ensure_ascii=False))

                    if not got_first_token:
                        ttft = time.time() - start_time
                        got_first_token = True

                    if data.get("type") == "done":
                        final_answer = _extract_result(data)
                        break
                except json.JSONDecodeError:
                    raw_chunks.append(f"Decode Error: {json_str}")

            raw_str = "\n".join(raw_chunks)
        else:
            # ---- 普通 JSON POST 响应 ----
            ttft = time.time() - start_time
            raw_str = response.text
            try:
                data = response.json()
                if isinstance(data, dict):
                    final_answer = _extract_result(data)
                    print(f"[TripPlanner] Parsed JSON response, type={data.get('type')}", flush=True)
                else:
                    final_answer = str(data)
            except Exception as parse_err:
                print(f"[TripPlanner] JSON parse error: {parse_err}", flush=True)
                final_answer = raw_str

        if not final_answer:
            final_answer = "Error: No response content found." if not raw_str else "Raw data captured (parsing failed). See Raw Data."

        return json.dumps({
            "result": final_answer,
            "thinking": "",
            "inform_base": "",
            "raw": raw_str[:40000],   # 防止 raw 过大，飞书推荐每单元格不超 40000 字符
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Trip Planner API Request Timed Out (600s)"
    except Exception as e:
        print(f"[TripPlanner] Error: {e}")
        return f"Error: {e}"


def get_agent_qa_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Agent Q&A API client"""
    # Generate IDs if not provided
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    payload = {
        "query": message,
        "user_id": user_id,
        "session_id": session_id,
    }
    if extra_params:
        payload.update(extra_params)
    
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream"
    }

    print("=" * 60, flush=True)
    print(f"[Agent QA] URL: {url}", flush=True)
    print(f"[Agent QA] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Agent QA] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        response.raise_for_status()
        
        final_answer = ""
        thinking_process = []
        inform_base_process = []
        raw_chunks = []
        
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        # Parse based on message type
                        msg_type = data.get("type")
                        content = data.get("content") or data.get("text") or ""
                        
                        if msg_type == "token":
                            # Token stream - concatenate content
                            if content and isinstance(content, str):
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        elif msg_type == "done":
                            # Done signal - stop processing
                            break
                        elif msg_type == "reasoning":
                            if content:
                                thinking_process.append(content)
                        elif msg_type == "tools":
                            if content:
                                inform_base_process.append(f"[Tool] {content}")
                        elif msg_type == "text":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        else:
                            pass

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
        
        # Combine results
        thinking_str = "".join(thinking_process)
        inform_base_str = "\n".join(inform_base_process)
        raw_full_str = "\n".join(raw_chunks)
        
        # Fallback if empty
        if not final_answer:
            if thinking_str:
                final_answer = "Refers to thinking process for details."
            elif raw_chunks:
                final_answer = "Raw data captured (parsing failed). See Raw Data."
            else:
                final_answer = "Error: No response content found."

        return json.dumps({
            "result": final_answer, 
            "thinking": thinking_str,
            "inform_base": inform_base_str,
            "raw": raw_full_str,
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Agent Q&A API Request Timed Out (600s)"
    except Exception as e:
        print(f"Error calling Agent Q&A API: {e}")
        return f"Error: {e}"


def get_fitness_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Fitness API client

    Request body uses 'query' field instead of 'message'.
    Response: SSE stream with type=token and type=done events.
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]

    payload = {
        "query": message,
        "user_id": user_id,
        "session_id": session_id,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "*/*"
    }

    print("=" * 60, flush=True)
    print(f"[Fitness] URL: {url}", flush=True)
    print(f"[Fitness] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Fitness] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            print(f"[Fitness] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        final_answer = ""
        inform_base = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break

                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")

                        if msg_type == "token":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        elif msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content:
                                final_answer = content
                            # Extract fitness_list to inform_base
                            response_data = data.get("data", {})
                            fitness_list = response_data.get("fitness_list", {})
                            if fitness_list:
                                inform_base = json.dumps(fitness_list, ensure_ascii=False)

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        if not final_answer:
            final_answer = "Error: No response content found from Fitness API."

        return json.dumps({
            "result": final_answer,
            "thinking": "",
            "inform_base": inform_base,
            "raw": "\n".join(raw_chunks),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Fitness API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Fitness] Error: {e}")
        return f"Error: {str(e)}"


def get_flight_agent_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Flight Agent API client

    Request body uses 'query' field.
    Response: SSE stream with type=token and type=done events.
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]

    payload = {
        "query": message,
        "user_id": user_id,
        "session_id": session_id,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[Flight Agent] URL: {url}", flush=True)
    print(f"[Flight Agent] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Flight Agent] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            print(f"[Flight Agent] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        final_answer = ""
        inform_base = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break

                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")

                        if msg_type == "token":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        elif msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content:
                                final_answer = content
                            # Extract flight_list to inform_base
                            response_data = data.get("data", {})
                            flight_list = response_data.get("flight_list")
                            if flight_list:
                                inform_base = json.dumps(flight_list, ensure_ascii=False)
                            else:
                                # If no flight_list, include semantic_info
                                meta_info = data.get("meta", {})
                                semantic_info = meta_info.get("semantic_info", {})
                                if semantic_info:
                                    inform_base = json.dumps(semantic_info, ensure_ascii=False)

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        if not final_answer:
            final_answer = "Error: No response content found from Flight Agent."

        return json.dumps({
            "result": final_answer,
            "thinking": "",
            "inform_base": inform_base,
            "raw": "\n".join(raw_chunks),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Flight Agent API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Flight Agent] Error: {e}")
        return f"Error: {str(e)}"


def get_esim_agent_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """eSIM Agent API client

    Request body uses 'query' field.
    Response: SSE stream with type=token and type=done events.
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]

    payload = {
        "query": message,
        "user_id": user_id,
        "session_id": session_id,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "*/*"
    }

    print("=" * 60, flush=True)
    print(f"[eSIM Agent] URL: {url}", flush=True)
    print(f"[eSIM Agent] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[eSIM Agent] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            print(f"[eSIM Agent] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        final_answer = ""
        inform_base = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break

                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")

                        if msg_type == "token":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        elif msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content:
                                final_answer = content
                            # Extract esim_list to inform_base
                            response_data = data.get("data", {})
                            esim_list = response_data.get("esim_list")
                            if esim_list:
                                inform_base = json.dumps(esim_list, ensure_ascii=False)
                            else:
                                # If no esim_list, include semantic_info
                                meta_info = data.get("meta", {})
                                semantic_info = meta_info.get("semantic_info", {})
                                if semantic_info:
                                    inform_base = json.dumps(semantic_info, ensure_ascii=False)

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        if not final_answer:
            final_answer = "Error: No response content found from eSIM Agent."

        return json.dumps({
            "result": final_answer,
            "thinking": "",
            "inform_base": inform_base,
            "raw": "\n".join(raw_chunks),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: eSIM Agent API Request Timed Out (600s)"
    except Exception as e:
        print(f"[eSIM Agent] Error: {e}")
        return f"Error: {str(e)}"


def get_faq_zzairport_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """FAQ 郑州机场 API client

    Request body uses 'message' field.
    Response: Standard JSON with 'answer' and 'tool_content' fields.
    """
    if user_id is None:
        user_id = str(uuid.uuid4())

    payload = {
        "session_id": session_id or str(uuid.uuid4()),
        "message": message,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[FAQ_郑州机场] URL: {url}", flush=True)
    print(f"[FAQ_郑州机场] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[FAQ_郑州机场] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, timeout=600)

        if not response.ok:
            print(f"[FAQ_郑州机场] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        data = response.json()
        ttft = time.time() - start_time

        # Extract answer and tool_content
        answer = data.get("answer", "")
        tool_content = data.get("tool_content", [])

        if not answer:
            answer = "Error: No answer found in response."

        return json.dumps({
            "result": answer,
            "thinking": "",
            "inform_base": json.dumps(tool_content, ensure_ascii=False) if tool_content else "",
            "raw": json.dumps(data, ensure_ascii=False),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: FAQ_郑州机场 API Request Timed Out (600s)"
    except Exception as e:
        print(f"[FAQ_郑州机场] Error: {e}")
        return f"Error: {str(e)}"


def get_dc_qa_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """DC_QA API client

    Request body uses 'query' field.
    Response: SSE stream with type=token and type=done events.
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]

    payload = {
        "user_id": user_id,
        "session_id": session_id,
        "query": message,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[DC_QA] URL: {url}", flush=True)
    print(f"[DC_QA] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[DC_QA] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            print(f"[DC_QA] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        final_answer = ""
        inform_base = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break

                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        msg_type = data.get("type")
                        content = data.get("content", "")

                        if msg_type == "token":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        elif msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            # done 事件的 content 可能是嵌套对象
                            if isinstance(content, dict):
                                # 提取嵌套的响应内容
                                if "intent" in content:
                                    inform_base = json.dumps(content, ensure_ascii=False)
                            elif isinstance(content, str) and content:
                                final_answer = content

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        if not final_answer:
            final_answer = "Error: No response content found from DC_QA."

        return json.dumps({
            "result": final_answer,
            "thinking": "",
            "inform_base": inform_base,
            "raw": "\n".join(raw_chunks),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: DC_QA API Request Timed Out (600s)"
    except Exception as e:
        print(f"[DC_QA] Error: {e}")
        return f"Error: {str(e)}"


def get_hotel_response(message: str, url: str, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Hotel streaming API client
    
    Uses the health check payload format with 'ex' field containing semantic_info.
    Response format: type=done, agent=hotel, content contains AI response, data contains hotel_list.
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    if session_id is None:
        session_id = str(uuid.uuid4())[:8]
    
    payload = {
        "message": message,
        "user_id": user_id,
    }
    if extra_params:
        # 对 hotel 的 ex.semantic_info.userMessage 自动填充当前 message
        ex = extra_params.get("ex", {})
        if isinstance(ex, dict):
            semantic = ex.get("semantic_info", {})
            if isinstance(semantic, dict) and not semantic.get("userMessage"):
                extra_params = deep_merge(extra_params, {"ex": {"semantic_info": {"userMessage": message}}})
            # 确保 missing_fields 是数组
            if "missing_fields" not in ex or not isinstance(ex["missing_fields"], list):
                if not isinstance(extra_params.get("ex", {}), dict):
                    extra_params["ex"] = {}
                extra_params["ex"]["missing_fields"] = ex.get("missing_fields", [])
        payload.update(extra_params)
    
    headers = {
        "Content-Type": "application/json",
        "accept": "application/json"
    }

    print("=" * 60, flush=True)
    print(f"[Hotel] URL: {url}", flush=True)
    print(f"[Hotel] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Hotel] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)
    
    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        
        if not response.ok:
            print(f"[Hotel] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"
            
        final_answer = ""
        raw_chunks = []
        inform_base = ""
        ttft = 0.0
        got_first_token = False
        
        for line in response.iter_lines():
            if line:
                decoded_line = line.decode('utf-8')
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))
                        
                        msg_type = data.get("type")
                        agent = data.get("agent")
                        content = data.get("content", "")
                        
                        # Handle token streaming (type=token, agent=main)
                        if msg_type == "token":
                            if content:
                                if not got_first_token:
                                    ttft = time.time() - start_time
                                    got_first_token = True
                                final_answer += content
                        
                        # Handle done event (type=done, agent=hotel)
                        elif msg_type == "done":
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            if content:
                                final_answer = content
                            # Extract hotel_list metadata
                            hotel_data = data.get("data", {})
                            if hotel_data.get("hotel_list"):
                                hotel_count = len(hotel_data["hotel_list"])
                                inform_base = f"返回 {hotel_count} 家酒店"
                            # Extract metadata
                            metadata = data.get("metadata", {})
                            if metadata:
                                semantic = metadata.get("semantic_info", {})
                                if semantic:
                                    inform_base += f"\n目的地: {semantic.get('destination', 'N/A')}"
                                    inform_base += f"\n入住: {semantic.get('checkInDate', 'N/A')} - {semantic.get('checkOutDate', 'N/A')}"
                                
                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue
                        
        if not final_answer:
            final_answer = "Error: No response content found from Hotel API."
            
        return json.dumps({
            "result": final_answer, 
            "thinking": "",
            "inform_base": inform_base,
            "raw": "\n".join(raw_chunks),
            "ttft": ttft
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Hotel API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Hotel] Error: {e}")
        return f"Error: {str(e)}"


def get_dify_workflow_response(message: str, url: str, token: str = None, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Dify Workflow API client (extracts answer from workflow_finished event).
    
    This is for Dify APIs that return the final answer in the workflow_finished event's
    data.outputs.answer field, rather than streaming message tokens.
    
    Token format: "x-app-code|x-app-passport" (separated by |)
    """
    if user_id is None:
        user_id = str(uuid.uuid4())
    
    # Parse token: "x-app-code|x-app-passport"
    app_code, app_passport = "", ""
    if token and "|" in token:
        parts = token.split("|", 1)
        app_code, app_passport = parts[0], parts[1]
    
    import re as _re
    _uuid_pattern = _re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', _re.IGNORECASE
    )
    conversation_id = session_id if session_id and _uuid_pattern.match(session_id) else ""

    payload = {
        "query": message,
        "conversation_id": conversation_id,
    }
    if extra_params:
        payload.update(extra_params)

    headers = {
        "Content-Type": "application/json",
        "Accept": "*/*",
        "x-app-code": app_code,
        "x-app-passport": app_passport,
    }

    print("=" * 60, flush=True)
    print(f"[DifyWorkflow] URL: {url}", flush=True)
    print(f"[DifyWorkflow] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[DifyWorkflow] Request Headers: {headers}", flush=True)
    print("=" * 60, flush=True)

    try:
        start_time = time.time()
        response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            print(f"[DifyWorkflow] API Error {response.status_code}: {response.text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {response.text}"

        final_answer = ""
        raw_chunks = []
        ttft = 0.0
        got_first_token = False

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode("utf-8")
                if decoded_line.startswith("data: "):
                    json_str = decoded_line[6:]
                    if json_str.strip() == "[DONE]":
                        break
                    try:
                        data = json.loads(json_str)
                        raw_chunks.append(json.dumps(data, ensure_ascii=False))

                        event = data.get("event", "")

                        if event == "workflow_finished":
                            # Extract answer from outputs
                            if not got_first_token:
                                ttft = time.time() - start_time
                                got_first_token = True
                            outputs = data.get("data", {}).get("outputs", {})
                            final_answer = outputs.get("answer", "")

                        elif event == "error":
                            err_msg = data.get("message", "Unknown DifyWorkflow error")
                            return f"Error: DifyWorkflow returned error event: {err_msg}"

                    except json.JSONDecodeError:
                        raw_chunks.append(f"Decode Error: {json_str}")
                        continue

        if not final_answer:
            final_answer = "Error: No answer content found in workflow_finished event."

        return json.dumps(
            {
                "result": final_answer,
                "thinking": "",
                "inform_base": "",
                "raw": "\n".join(raw_chunks),
                "ttft": ttft,
            },
            ensure_ascii=False,
        )

    except requests.exceptions.Timeout:
        return "Error: DifyWorkflow API Request Timed Out (600s)"
    except Exception as e:
        print(f"[DifyWorkflow] Error: {e}")
        return f"Error: {str(e)}"


# ──────────────────────────────────────────────────────────────
# Portal IM（公网 IM 门户接口）客户端
#
# 架构：所有 agent（hotel/fitness/flight/limo/esim/supervisor...）都走同一个接口，
#      由服务端 supervisor 基于 query 意图自动路由到对应子 agent。
#
# 调用流程（两步）：
#   1. POST {base}/api/customer/im/conversation/init  → 拿到服务端 sessionId
#   2. POST {base}/api/customer/im/sendStreamMsg        → SSE 流式对话（同 sessionId 维持多轮上下文）
#
# SSE 事件格式：
#   {"type": "content", "content": "...", "agent_id": "...", "is_thinking": true/false, ...}
#     - is_thinking=true  → 各 agent（intent_classification/supervisor/summarize/各子agent）的过程输出 → thinking
#     - is_thinking=false → 最终答案（agent_id=summarize）→ result
#   {"type": "done", "data": {"agents_info": [...]}, "meta": {...}} → 结构化结果 + 元信息 → inform_base
#   data:[DONE] → 流结束
#
# Payload：基础字段（sessionId/msgContent/randomId）必填，其余字段（query/user_id/session_id/lob/extra_args）
#   是"健身/eSIM/附近"路径额外携带的字段，但实测对其他场景无副作用，统一全量发送即可。
#   coordinates 可选：附近健身 / eSIM 定位场景传 "lat, lng"，由 request_params.coordinates 配置。
# ──────────────────────────────────────────────────────────────

# 本地 session_id → 门户会话缓存（多轮 case 依赖此缓存复用同一个门户会话，并锁定所用 token）
#  value: {"portal_sid": str, "token": str}
_PORTAL_SESSION_CACHE = {}
# token 池轮转游标 + 锁（并发下线程安全地给每个新会话分配不同 token，避免单 token 被限流）
_PORTAL_TOKEN_LOCK = threading.Lock()
_PORTAL_TOKEN_RR = 0
# 默认门户配置行名：直连 Agent 未显式配置 portal_url 时，仅借用该行的门户地址（token 仍用本行的）
DEFAULT_PORTAL_CONFIG_NAME = "Portal IM (UAT)"

# token 池分隔符：竖线（兼容换行/逗号/分号）。JWT 为 base64url 编码，仅含 [A-Za-z0-9_-.]，
# 不会出现这些分隔字符，故可安全拆分。
_TOKEN_SPLIT_RE = re.compile(r"[|\n,;]+")


def _split_portal_tokens(token: str) -> list:
    """把 token 字段拆成 token 池（去空白、去重、保持顺序）。"""
    if not token:
        return []
    result = []
    for part in _TOKEN_SPLIT_RE.split(token.strip()):
        part = part.strip()
        if part and part not in result:
            result.append(part)
    return result


def _jwt_expiry_ts(token: str):
    """解析 JWT 的 exp 字段，返回 epoch 秒；解析失败或缺失返回 None。"""
    try:
        payload = token.split(".")[1]
        payload += "=" * (4 - len(payload) % 4)
        import base64 as _b64
        claims = json.loads(_b64.urlsafe_b64decode(payload))
        return claims.get("exp")
    except Exception:
        return None


def _drop_expired_tokens(tokens: list) -> list:
    """过滤掉已过期的 token；exp 解析不出来的保留（交给服务端校验）。"""
    now = time.time()
    out = []
    for t in tokens:
        exp = _jwt_expiry_ts(t)
        if exp is None or exp >= now:
            out.append(t)
    return out


def _assign_token_for_session(session_id: str, tokens: list) -> str:
    """为某个本地会话选定 token：多轮复用已分配的 token；新会话按轮转取下一个。

    若缓存里的 token 已不在当前 token 池中（设置页刚换过 token），则丢弃该会话的缓存，
    避免继续拿旧 token 去请求而 401。
    """
    global _PORTAL_TOKEN_RR
    with _PORTAL_TOKEN_LOCK:
        cached = _PORTAL_SESSION_CACHE.get(session_id)
        if cached:
            if cached.get("token") in tokens:
                return cached["token"]
            _PORTAL_SESSION_CACHE.pop(session_id, None)
        chosen = tokens[_PORTAL_TOKEN_RR % len(tokens)]
        _PORTAL_TOKEN_RR += 1
        return chosen


def _portal_init_session(base_url: str, headers_base: dict, extra_params: dict) -> str:
    """调用 conversation/init 获取门户 sessionId"""
    init_url = base_url.rstrip("/") + "/api/customer/im/conversation/init"
    payload = {
        "source": extra_params.get("source", ""),
        "channel": extra_params.get("channel", "JUPITA"),
    }
    init_headers = {**headers_base, "Accept": "application/json"}
    try:
        print(f"[Portal IM init] URL: {init_url}", flush=True)
        print(f"[Portal IM init] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
        print(f"[Portal IM init] Request Headers: {init_headers}", flush=True)
        resp = requests.post(
            init_url,
            json=payload,
            headers=init_headers,
            timeout=60,
        )
        if not resp.ok:
            return f"❌ SERVER DETAIL ({resp.status_code}) [portal init]: {resp.text[:500]}"
        body = resp.json()
        if str(body.get("code")) != "200" or not body.get("success", False):
            return f"❌ SERVER DETAIL (init) [portal init]: {body.get('msg', 'Unknown error')}"
        session_id = (body.get("data") or {}).get("sessionId")
        if not session_id:
            return f"❌ SERVER DETAIL (init) [portal init]: sessionId not found in response: {str(body)[:500]}"
        return str(session_id)
    except requests.exceptions.Timeout:
        return "Error: Portal init request timed out (60s)"
    except Exception as e:
        return f"Error: Portal init failed: {e}"


def _ensure_portal_session(local_session_id: str, portal_url: str, portal_token: str, portal_extra_params: dict = None) -> str:
    """确保本地会话对应一个真实有效的门户 sessionId（供直连 Agent 复用门户身份/上下文）。

    返回门户 sessionId；失败时返回以 "❌"/"Error" 开头的错误串（与 _portal_init_session 一致）。
    """
    if not portal_url:
        return "Error: Portal 会话配置缺少 url，无法创建会话。"
    tokens = _drop_expired_tokens(_split_portal_tokens(portal_token))
    if not tokens:
        return ("Error: 门户会话 token 未配置或已全部过期，无法创建会话。"
                "请在 Settings 中更新「当前接口配置行」的 Token。")

    token = _assign_token_for_session(local_session_id, tokens)
    cached = _PORTAL_SESSION_CACHE.get(local_session_id)
    if cached and cached.get("portal_sid") and cached.get("token") == token:
        return cached["portal_sid"]

    extra = portal_extra_params or {}
    headers = {
        "Content-Type": "application/json",
        "token": token,
        "lang": extra.get("lang", "en-US"),
        "currency": extra.get("currency", "BRL"),
    }
    portal_sid = _portal_init_session(portal_url, headers, extra)
    if portal_sid.startswith("❌") or portal_sid.startswith("Error"):
        return portal_sid

    _PORTAL_SESSION_CACHE[local_session_id] = {"portal_sid": portal_sid, "token": token}
    print(f"[Portal Session] local={local_session_id} -> portal_sid={portal_sid}", flush=True)
    return portal_sid


def get_portal_im_response(message: str, url: str, token: str = None, user_id: str = None, session_id: str = None, extra_params: dict = None) -> str:
    """Portal IM（公网门户）流式接口客户端

    Args:
        message: 用户消息
        url: 门户 base URL（如 https://dc-portal-api-uk-uat.dragonpass.com）
        token: JWT token（header: token）；支持多个用 `|` 分隔（兼容换行/逗号/分号）构成 token 池
        session_id: 本地会话 ID；同一 ID 的多次调用复用同一门户会话（多轮上下文）
        extra_params: request_params（channel/source/lang/currency/payload_format）
    """
    extra_params = extra_params or {}
    if session_id is None:
        session_id = str(uuid.uuid4())

    # —— Token 池 ——
    # 支持在 Settings 的 Token 列填多个 token（`|` 分隔），并发执行时不同会话轮转使用不同 token，
    # 避免单个账号/单 token 被限流或排队。dify_workflow 等其它类型不受影响（逻辑只在 portal_im 生效）。
    tokens = _drop_expired_tokens(_split_portal_tokens(token))
    if not tokens:
        return ("Error: Portal IM token 未配置或已全部过期。请在 Settings 页面找到对应 API 配置，"
                "在 Token 列填入登录后的 JWT token（多个用 `|` 分隔，如 token1|token2，也可换行分隔）。"
                "token 有效期约 48 小时，过期需重新获取。")

    # 选定本会话使用的 token：多轮复用同一个 token（与门户 sessionId 一起缓存）
    token = _assign_token_for_session(session_id, tokens)

    # 提前解析 JWT exp（池已在上一步过滤，这里仅作兜底，避免白跑一轮网络请求）
    _exp = _jwt_expiry_ts(token)
    if _exp and _exp < time.time():
        import datetime as _dt
        _exp_str = _dt.datetime.fromtimestamp(_exp).strftime("%Y-%m-%d %H:%M")
        return (f"Error: Portal IM token 已于 {_exp_str} 过期。"
                "请重新获取新 token，并在 Settings 页面更新。")

    headers_base = {
        "Content-Type": "application/json",
        "token": token,
        "lang": extra_params.get("lang", "en-US"),
        "currency": extra_params.get("currency", "BRL"),
    }

    # 获取/复用门户 sessionId（与分配到的 token 一起缓存，保证多轮上下文一致）
    cached = _PORTAL_SESSION_CACHE.get(session_id)
    portal_sid = cached.get("portal_sid") if cached else None
    if portal_sid is None:
        portal_sid = _portal_init_session(url, headers_base, extra_params)
        if portal_sid.startswith("❌") or portal_sid.startswith("Error"):
            return portal_sid  # init 失败，直接返回错误
        _PORTAL_SESSION_CACHE[session_id] = {"portal_sid": portal_sid, "token": token}

    random_id = f"tester_{uuid.uuid4().hex[:16]}"

    # 统一 payload：基础字段 + 健身/eSIM 扩展字段（加在基础字段上，对 hotel/flight/limo 等场景无副作用）
    extra_args = {"sessionId": portal_sid}
    coords = extra_params.get("coordinates")
    if coords:
        extra_args["coordinates"] = coords
    # extra_args_custom：注入任意自定义键（如 app_name / timezone），sessionId 不允许被覆盖
    for k, v in (extra_params.get("extra_args_custom") or {}).items():
        if k != "sessionId":
            extra_args[k] = v

    payload = {
        "sessionId": portal_sid,
        "msgContent": message,
        "randomId": random_id,
        "query": message,
        "user_id": portal_sid,
        "session_id": portal_sid,
        "lob": extra_params.get("lob", ""),
        "extra_args": extra_args,
    }

    headers = {**headers_base, "Accept": "text/event-stream"}
    send_url = url.rstrip("/") + "/api/customer/im/sendStreamMsg"

    print("=" * 60, flush=True)
    print(f"[Portal IM] URL: {send_url}", flush=True)
    print(f"[Portal IM] Portal sessionId: {portal_sid} (local: {session_id})", flush=True)
    print(f"[Portal IM] Request Payload:\n{json.dumps(payload, ensure_ascii=False, indent=2)}", flush=True)
    print(f"[Portal IM] Request Headers: {headers}", flush=True)
    if coords:
        print(f"[Portal IM] coordinates: {coords}", flush=True)
    print("=" * 60, flush=True)

    # 单个 SSE chunk / 汇总字段的截断上限（done 事件含酒店列表等大 JSON，防止 raw/inform_base 撑爆存储与页面）
    MAX_CHUNK_LEN = 100_000
    MAX_TOTAL_LEN = 300_000
    MAX_INFORM_BASE_LEN = 100_000

    try:
        start_time = time.time()
        response = requests.post(send_url, json=payload, headers=headers, stream=True, timeout=600)

        if not response.ok:
            err_text = response.text[:1000]
            # 401/token 过期等错误时使缓存的 sessionId 失效，下次调用重新 init
            _PORTAL_SESSION_CACHE.pop(session_id, None)
            print(f"[Portal IM] API Error {response.status_code}: {err_text}")
            return f"❌ SERVER DETAIL ({response.status_code}): {err_text}"

        answer_parts = []
        thinking_parts = []
        content_raw_chunks = []  # type=content 的原始行（回复正文流），拼接时完整保留
        other_raw_chunks = []    # 其他事件（done 大 JSON/session 等），拼接时共享剩余预算
        inform_base_data = None
        ttft = 0.0
        got_first_answer = False
        last_thinking_agent = None
        last_data_time = time.time()
        MAX_STREAM_DURATION = 180  # 单条消息 SSE 流最长 180s，超过主动断开
        MAX_IDLE_SECONDS = 60      # 连续 60s 无新消息则认为流结束

        for line in response.iter_lines():
            if line:
                decoded_line = line.decode("utf-8")
                # 兼容 "data: {...}" 与 "data:{...}" 两种前缀写法
                if decoded_line.startswith("data:"):
                    json_str = decoded_line[5:].strip()
                    if json_str == "[DONE]":
                        break
                    try:
                        data = json.loads(json_str)
                    except json.JSONDecodeError:
                        chunk = f"Decode Error: {json_str[:500]}"
                        other_raw_chunks.append(chunk)
                        continue

                    raw_s = json.dumps(data, ensure_ascii=False)
                    if len(raw_s) > MAX_CHUNK_LEN:
                        raw_s = raw_s[:MAX_CHUNK_LEN] + f'...[truncated, total {len(raw_s)} chars]'
                    # 回复内容行单独收集：raw 总预算优先保留这部分，
                    # 避免回复原文被 done 等大 JSON 挤出截断范围（调试时看不到完整回复）
                    if data.get("type") == "content":
                        content_raw_chunks.append(raw_s)
                    else:
                        other_raw_chunks.append(raw_s)

                    msg_type = data.get("type")
                    content = data.get("content") or ""
                    is_thinking = bool(data.get("is_thinking", False))

                    if msg_type == "content":
                        if content:
                            if is_thinking:
                                # agent 切换时加标签，便于区分各阶段（避免每个 token 都带前缀）
                                agent = data.get("agent_id") or "unknown"
                                if agent != last_thinking_agent:
                                    thinking_parts.append(f"\n[{agent}] ")
                                    last_thinking_agent = agent
                                thinking_parts.append(content)
                            else:
                                if not got_first_answer:
                                    ttft = time.time() - start_time
                                    got_first_answer = True
                                answer_parts.append(content)
                    elif msg_type == "done":
                        # 结构化结果（agents_info + meta）→ inform_base
                        inform_base_data = {
                            "agents_info": (data.get("data") or {}).get("agents_info"),
                            "meta": data.get("meta"),
                        }
                        # done 事件就是 SSE 流结束信号，后面不会再发 [DONE]，直接退出
                        break

        # 拼接 raw：回复内容(content 行)完整保留在前；其他事件共享剩余预算，
        # 超出部分截断保留头部并标记。总量仍不超过 MAX_TOTAL_LEN。
        # 行顺序变为 content 在前 / 其他在后，均为合法 NDJSON 行，
        # _extract_assertion_response 逐行解析、顺序无关，不受影响。
        content_str = "\n".join(content_raw_chunks)
        other_str = "\n".join(other_raw_chunks)
        if len(content_str) > MAX_TOTAL_LEN:
            # 极端情况：回复内容本身超总预算，才截断回复原文
            content_str = content_str[:MAX_TOTAL_LEN] + f"\n...[truncated, total {len(content_str)} chars]"
            other_str = ""
        else:
            _remaining = MAX_TOTAL_LEN - len(content_str)
            if len(other_str) > _remaining:
                other_str = other_str[:max(0, _remaining)] + f"\n...[other events truncated, total {len(other_str)} chars]"
        raw_full_str = content_str + ("\n" + other_str if other_str else "")

        final_answer = "".join(answer_parts)
        thinking_text = "".join(thinking_parts)

        if not final_answer:
            if content_raw_chunks or other_raw_chunks:
                final_answer = "Raw data captured (no answer content). See Raw Data."
            else:
                final_answer = "Error: No response content found."
            if not got_first_answer:
                ttft = time.time() - start_time

        inform_base_str = ""
        if inform_base_data is not None:
            inform_base_str = json.dumps(inform_base_data, ensure_ascii=False)
            if len(inform_base_str) > MAX_INFORM_BASE_LEN:
                inform_base_str = inform_base_str[:MAX_INFORM_BASE_LEN] + f'...[truncated, total {len(inform_base_str)} chars]'

        return json.dumps({
            "result": final_answer,
            "thinking": thinking_text,
            "inform_base": inform_base_str,
            "raw": raw_full_str,
            "ttft": ttft,
        }, ensure_ascii=False)

    except requests.exceptions.Timeout:
        return "Error: Portal IM API Request Timed Out (600s)"
    except Exception as e:
        print(f"[Portal IM] Error: {e}")
        return f"Error: {e}"


def get_chat_response(message: str, api_name: str = "Bundle API", user_id: str = None, session_id: str = None) -> str:
    """Unified API call function - selects the appropriate API based on api_name"""
    
    configs = load_api_configs()
    config = configs.get(api_name)
    
    if not config:
        return f"Error: API Configuration '{api_name}' not found."
    
    # 合并默认值
    merged = merge_config_with_defaults(config)
    url = merged["url"]
    token = merged["token"]
    extra_params = merged["request_params"]

    if not url:
        return f"Error: No URL configured for '{api_name}'."
        
    api_type = config.get("type", "bundle")

    # —— 直连 Agent 统一注入真实门户会话 ——
    # 在配置的 request_params 里加 {"use_portal_session": true} 即可启用：
    # 首次调用时用 token 调 conversation/init 拿真实 sessionId，
    # 并覆盖 payload 的 user_id / session_id / extra_args.session_id（同一本地会话多轮复用）。
    #
    # token 归属规则：默认使用「本行自己的 token」建会话，做到每行接口配置独立；
    # 只有显式配置 "portal_config_name" 时才借用其它配置行的 token（旧行为）。
    # 门户地址：优先取本行 request_params 的 "portal_url"，否则回退到默认门户行的 url（只借地址）。
    use_portal_session = bool(extra_params.pop("use_portal_session", False))
    portal_config_name = extra_params.pop("portal_config_name", None)
    portal_url = extra_params.pop("portal_url", "") or ""
    if use_portal_session and api_type != "portal_im":
        if session_id is None:
            session_id = str(uuid.uuid4())[:8]
        if portal_config_name:
            # 显式指定：连 url + token 都用被指定的那一行
            portal_cfg = configs.get(portal_config_name)
            if not portal_cfg:
                return f"Error: 未找到门户会话配置 '{portal_config_name}'，无法创建会话。"
            portal_url = portal_url or (portal_cfg.get("url") or "")
            portal_token = portal_cfg.get("token") or ""
            portal_params = portal_cfg.get("request_params") or {}
        else:
            # 默认：用本行的 token；url 缺省时只借用默认门户行的地址
            if not portal_url:
                portal_url = (configs.get(DEFAULT_PORTAL_CONFIG_NAME) or {}).get("url") or ""
            portal_token = token or ""
            portal_params = extra_params
        if not portal_url:
            return (f"Error: '{api_name}' 无法创建门户会话：未配置 portal_url，"
                   f"且默认门户配置 '{DEFAULT_PORTAL_CONFIG_NAME}' 不存在。")
        if not portal_token:
            return (f"Error: '{api_name}' 未配置 token，无法创建门户会话。"
                    "请在 Settings 该行的 Token 列填入 JWT token。")
        portal_sid = _ensure_portal_session(
            session_id,
            portal_url,
            portal_token,
            portal_params,
        )
        if portal_sid.startswith("❌") or portal_sid.startswith("Error"):
            return portal_sid
        user_id = portal_sid
        session_id = portal_sid
        extra_params["user_id"] = portal_sid
        extra_params["session_id"] = portal_sid
        extra_args = extra_params.get("extra_args")
        if not isinstance(extra_args, dict):
            extra_args = {}
            extra_params["extra_args"] = extra_args
        extra_args["session_id"] = portal_sid

    if api_type == "skills":
        return get_skills_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "flight":
        return get_flight_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "limo":
        return get_limo_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "dify":
        return get_dify_response(message, url=url, token=token, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "agent_qa":
        return get_agent_qa_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "ai_engineering":
        return get_ai_engineering_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "entitlements":
        return get_entitlements_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "trip_planner":
        return get_trip_planner_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "translation":
        return get_translation_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "hotel":
        return get_hotel_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "fitness":
        return get_fitness_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "flight_agent":
        return get_flight_agent_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "esim_agent":
        return get_esim_agent_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "faq_zzairport":
        return get_faq_zzairport_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "dc_qa":
        return get_dc_qa_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "dify_workflow":
        return get_dify_workflow_response(message, url=url, token=token, user_id=user_id, session_id=session_id, extra_params=extra_params)
    elif api_type == "portal_im":
        return get_portal_im_response(message, url=url, token=token, user_id=user_id, session_id=session_id, extra_params=extra_params)
    else:
        return get_bundle_response(message, url=url, user_id=user_id, session_id=session_id, extra_params=extra_params)


def get_available_apis():
    """Return list of available API names"""
    logger.debug("get_available_apis() 调用")
    result = list(load_api_configs().keys())
    logger.debug(f"get_available_apis() 返回: {result}")
    return result


if __name__ == "__main__":
    pass
    # verification
    # print("Testing Bundle API...")
    # resp = get_chat_response("book a car", api_name="Bundle API")
    # print(f"Bundle Response: {resp}")
    

