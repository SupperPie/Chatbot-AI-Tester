import os
import time
import asyncio
import nest_asyncio
import pandas as pd
from typing import List, Dict, Any

# Ensure we can import chat client from root
import sys
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from chat_client import get_chat_response
from dotenv import load_dotenv

# ---------- API call retry helper (Task: job-resilience-and-continue) ----------
# 对瞬时网络异常做 3 次指数退避重试；业务返回的错误字符串（"Error: ..."）不重试，
# 因为那是被测系统的业务错误，重试无意义。
#
# 瞬时网络错误的两类形态（都要重试）：
#   1. 抛出的 requests 异常（ConnectionError/Timeout/ChunkedEncodingError 等）
#   2. chat_client 各 client 内部 except 兜底后返回的 "Error: {异常}" 字符串
#      （如 SSE 流被服务端提前断开时的 "Error: Response ended prematurely"）。
#      这类字符串若不识别会绕过重试直接判失败，所以按特征匹配后同样走重试。
#      业务错误（"❌ SERVER DETAIL"、配置缺失/token 过期等）不含这些特征，仍不重试。
_TRANSIENT_NET_ERROR_PATTERNS = (
    "response ended prematurely",   # ChunkedEncodingError / ProtocolError：SSE 流未正常结束连接即断
    "connection broken",
    "connection reset",
    "connection aborted",
    "connection refused",
    "remote end closed connection",  # RemoteDisconnected
    "max retries exceeded",          # requests 连接失败重试耗尽
    "read timed out",
    "timed out",                     # 兜底：各类 timeout 字符串（含 Portal IM 600s / init 60s）
    "sslerror",                      # requests.exceptions.SSLError：TLS 层瞬时错误
    "eof occurred",                  # 'EOF occurred in violation of protocol'：TLS 握手被对端提前断开
)


def _is_transient_net_error_str(resp) -> bool:
    """判断 chat_client 返回的字符串是否为瞬时网络错误（可重试）。"""
    if not isinstance(resp, str) or not resp.lstrip().startswith("Error"):
        return False
    low = resp.lower()
    return any(p in low for p in _TRANSIENT_NET_ERROR_PATTERNS)


def _call_chat_with_retry(*args, max_retries: int = 3, base_delay: float = 1.0, **kwargs):
    """Wrap get_chat_response with retry on transient network exceptions.

    Retries on requests-level exceptions (ConnectionError/Timeout) and bare
    ConnectionError/TimeoutError. Other exceptions (e.g. value errors, business
    logic) propagate immediately. Also retries on transient network error
    strings returned by chat_client (e.g. "Error: Response ended prematurely").
    """
    try:
        import requests as _requests
        retry_excs = (
            _requests.exceptions.ConnectionError,
            _requests.exceptions.Timeout,
            _requests.exceptions.ChunkedEncodingError,
            ConnectionError,
            TimeoutError,
        )
    except ImportError:
        retry_excs = (ConnectionError, TimeoutError)

    last_exc = None
    resp = None
    for attempt in range(max_retries):
        try:
            resp = get_chat_response(*args, **kwargs)
            if _is_transient_net_error_str(resp):
                last_exc = resp
            else:
                return resp
        except retry_excs as e:
            last_exc = e
        if attempt < max_retries - 1:
            sleep_s = base_delay * (2 ** attempt)
            print(f"[retry] API call failed ({last_exc}), retry {attempt + 1}/{max_retries - 1} after {sleep_s}s")
            time.sleep(sleep_s)
    # 重试耗尽：异常按原语义 raise；错误字符串原样返回（保持原有错误展示与判分逻辑）
    if isinstance(last_exc, BaseException):
        raise RuntimeError(f"API call failed after {max_retries} retries: {last_exc}")
    return resp
# -------------------------------------------------------------------------------

load_dotenv(override=True)

# 必须在导入 deepeval 之前关闭其遥测：deepeval 3.x 的 telemetry 在 import 阶段会调用
# sentry_sdk.init(profiles_sample_rate=...)，若容器内 sentry-sdk 未带 profiling 支持，
# 会抛 "Unknown option 'profiles_sample_rate'" 导致整个应用启动失败；
# 同时它还会请求 ipify/posthog，无外网环境下会阻塞启动。
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "YES"

GEval = None
FaithfulnessMetric = None
ConversationalGEval = None
try:
    from deepeval.metrics import GEval, FaithfulnessMetric
except ImportError:
    try:
        from deepeval.metrics.g_eval import GEval
        from deepeval.metrics.faithfulness import FaithfulnessMetric
    except ImportError:
        # Both import paths failed — leave GEval and FaithfulnessMetric as None
        # so the rest of the code can check for None safely.
        print("Warning: Failed to import GEval and FaithfulnessMetric. Metrics will be skipped.")

# Import ConversationalGEval for multi-turn evaluation
try:
    from deepeval.metrics import ConversationalGEval
except ImportError:
    try:
        from deepeval.metrics.conversational_g_eval import ConversationalGEval
    except ImportError:
        print("Warning: Failed to import ConversationalGEval. Multi-turn evaluation will use fallback.")
try:
    from deepeval.test_case import LLMTestCase
except ImportError:
    # Provide a stub so the engine can still run and report failures gracefully
    class LLMTestCase:
        def __init__(self, input="", actual_output="", expected_output="", retrieval_context=None, **kwargs):
            self.input = input
            self.actual_output = actual_output
            self.expected_output = expected_output
            self.retrieval_context = retrieval_context or []

# Import ConversationalTestCase and Turn for multi-turn evaluation
ConversationalTestCase = None
Turn = None
try:
    from deepeval.test_case import ConversationalTestCase, Turn
except ImportError:
    print("Warning: Failed to import ConversationalTestCase/Turn. Multi-turn evaluation will use fallback.")
try:
    from deepeval.test_case import LLMTestCaseParams
except ImportError:
    # Older versions might not have this Enum
    class LLMTestCaseParams:
        INPUT = "input"
        ACTUAL_OUTPUT = "actual_output"
        EXPECTED_OUTPUT = "expected_output"
        CONTEXT = "context"
        RETRIEVAL_CONTEXT = "retrieval_context"

# MultiTurnParams: deepeval >= 3.x 提供，ConversationalGEval 在部分版本（服务器容器）
# 要求显式传 evaluation_params，否则 a_measure 报
# "GEval requires evaluation_params. Provide them at initialization or call pull() before evaluate."
try:
    from deepeval.test_case import MultiTurnParams
except ImportError:
    MultiTurnParams = None

try:
    from deepeval.models import GPTModel
except ImportError:
    class GPTModel:
        def __init__(self, *args, **kwargs): pass

try:
    from deepeval import assert_test
except ImportError:
    # assert_test is for pytest integration, likely not used in our custom runner
    # Mock it just in case
    def assert_test(*args, **kwargs): pass

try:
    # deepeval 3.x: prefer from deepeval.models
    from deepeval.models import DeepEvalBaseLLM
except ImportError:
    try:
        # Fallback for older versions
        from deepeval.models.base_model import DeepEvalBaseLLM
    except ImportError:
        # Mock it for environments without deepeval
        class DeepEvalBaseLLM:
            def __init__(self, *args, **kwargs): pass
            def load_model(self): return self
            def generate(self, prompt): return "DeepEval model not loaded."
            async def a_generate(self, prompt): return "DeepEval model not loaded."
            def get_model_name(self): return "MockModel"
import openai


def _safe_str(v) -> str:
    """将 pandas 读出的 NaN/None/数值等安全转为非空 str，空值返回 ''。"""
    if v is None:
        return ""
    try:
        import math
        if isinstance(v, float) and math.isnan(v):
            return ""
    except Exception:
        pass
    s = str(v).strip()
    if s in ("", "nan", "None", "NaN"):
        return ""
    return s


def _contains_chinese(text: str) -> bool:
    if not text:
        return False
    import re
    return re.search(r"[\u4e00-\u9fff]", text) is not None


def _stringify_field(v) -> str:
    """把 validation/overall_criteria 等字段安全转为字符串（dict → JSON），存 Text 列用。"""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    try:
        import json as _json
        return _json.dumps(v, ensure_ascii=False)
    except Exception:
        return str(v)


class SynchronousEvalModel(DeepEvalBaseLLM):
    def __init__(self, model_name, base_url, api_key):
        self.model_name = model_name
        self.base_url = base_url
        self.api_key = api_key
        
        # Check for OpenAI v1.x client availability
        if hasattr(openai, "OpenAI"):
            self.client = openai.OpenAI(
                base_url=base_url,
                api_key=api_key
            )
            self.is_v1 = True
        else:
            # Fallback for OpenAI v0.28.x
            self.client = None
            self.is_v1 = False
            # Note: In a multi-threaded app this global setting is risky, 
            # but for this simple deployment it's acceptable.
            openai.api_key = api_key
            openai.api_base = base_url

    def load_model(self):
        return self.client if self.is_v1 else self

    def generate(self, prompt: str) -> str:
        # Synchronous Generation
        try:
            if self.is_v1:
                response = self.client.chat.completions.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0
                )
                content = response.choices[0].message.content
            else:
                # OpenAI v0.28.x syntax
                response = openai.ChatCompletion.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0
                )
                content = response['choices'][0]['message']['content']
                
            # Clean up content to extract JSON for DeepEval
            import re
            content = content.strip()
            # Remove <think>...</think> if model is an R1 variant
            content = re.sub(r'<think>.*?</think>', '', content, flags=re.DOTALL).strip()
            
            # Extract JSON block from markdown if present
            json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', content, re.DOTALL)
            if json_match:
                return json_match.group(1).strip()
            
            # fallback: attempt to find the last {} block
            match = re.search(r'\{.*\}', content, re.DOTALL)
            if match:
                return match.group(0).strip()
                
            return content
        except Exception as e:
            return f"Error: {e}"

    async def a_generate(self, prompt: str) -> str:
        # Even if called asynchronously, we block and run sync
        # to ensure safety in this precarious loop environment.
        return self.generate(prompt)

    def get_model_name(self):
        return self.model_name

class TestEngine:
    _instance = None  # 模块级单例：避免每次 Run 都重新初始化 DeepEval 指标

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._initialized = True

        # Use our custom Synchronous Model
        self.custom_model = SynchronousEvalModel(
            model_name=os.getenv("COMPATIBLE_MODEL", "qwen3-max"), 
            base_url=os.getenv("COMPATIBLE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
            api_key=os.getenv("COMPATIBLE_API_KEY")
        )

        # Initialize metrics safely — deepeval may be missing or incompatible on this server
        self.correctness_metric = None
        self.faithfulness_metric = None
        try:
            if GEval is not None:
                self.correctness_metric = GEval(
                    name="Correctness",
                    criteria="请判断「实际输出」是否与「期望输出」一致/正确。要求：1) 关键信息（数字、日期、地点、实体）必须正确；2) 语义等价即可，表述方式可不同；3) 不要因为无关细节遗漏就扣分。请用简体中文输出理由，简洁说明通过或不通过的原因。",
                    evaluation_params=[LLMTestCaseParams.ACTUAL_OUTPUT, LLMTestCaseParams.EXPECTED_OUTPUT],
                    threshold=0.5,
                    model=self.custom_model
                )
        except Exception as e:
            print(f"WARNING: GEval metric initialization failed: {e}. Correctness scoring will be skipped.")
            self.correctness_metric = None

        try:
            if FaithfulnessMetric is not None:
                self.faithfulness_metric = FaithfulnessMetric(
                    threshold=0.5,
                    model=self.custom_model
                )
        except Exception as e:
            print(f"WARNING: FaithfulnessMetric initialization failed: {e}. Faithfulness scoring will be skipped.")
            self.faithfulness_metric = None
        
        # Initialize ConversationalGEval for multi-turn evaluation
        self.conversational_metric = None
        try:
            if ConversationalGEval is not None:
                _convo_kwargs = {}
                # 部分 deepeval 版本（服务器容器）要求显式传 evaluation_params；
                # 新版本（4.x）显式传入 [CONTENT, ROLE] 与其默认值一致，无副作用。
                if MultiTurnParams is not None:
                    _convo_kwargs["evaluation_params"] = [
                        MultiTurnParams.CONTENT,
                        MultiTurnParams.ROLE,
                    ]
                self.conversational_metric = ConversationalGEval(
                    name="Correctness",
                    criteria="请判断对话中助手的回复是否正确、有帮助且上下文连贯，符合用户的查询与期望结果。请用简体中文输出理由，简洁说明通过或不通过的原因。",
                    threshold=0.5,
                    model=self.custom_model,
                    **_convo_kwargs
                )
        except Exception as e:
            print(f"WARNING: ConversationalGEval initialization failed: {e}. Multi-turn will use fallback scoring.")
            self.conversational_metric = None

        # 注：原来这里会 _warmup_metrics() 同步发 2 次 LLM 请求预热，这是每次点击 Run
        # 都卡顿的主因。DeepEval 指标对象构造只是存配置（不发网络请求），真正的 LLM
        # 调用发生在 a_measure() 评分时，首条用例评分稍慢是可接受的。


    @staticmethod
    def _extract_assertion_response(raw_data, raw_response, actual_output) -> dict:
        """
        从 API 响应中构建用于断言验证的合并对象。
        - 解析 NDJSON 得到所有行 (__raw_lines__)
        - 默认取 type=done 消息作为主体（包含完整 data）
        - 附加 __raw_lines__ 供 scope 过滤使用
        - 附加 result 字段（拼接的完整文本）
        """
        import json as _json

        all_lines = []

        # 1. 尝试解析 raw_data 为 NDJSON
        if raw_data and isinstance(raw_data, str):
            for line in raw_data.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = _json.loads(line)
                    if isinstance(obj, dict):
                        all_lines.append(obj)
                except _json.JSONDecodeError:
                    continue

        if all_lines:
            # 找 done 消息作为主体
            done_msg = next((l for l in all_lines if l.get("type") == "done"), None)
            base = dict(done_msg) if done_msg else dict(all_lines[-1])
            # 附加 raw_lines 供 scope 过滤
            base['__raw_lines__'] = all_lines
            # 附加拼接的完整文本（兼容内部接口 type=token 和 portal_im type=content 两种 SSE 格式）
            if 'result' not in base:
                tokens = []
                for l in all_lines:
                    if l.get("type") in ("token", "content") and not l.get("is_thinking"):
                        d = l.get("data") or l.get("content")
                        if isinstance(d, str):
                            tokens.append(d)
                if tokens:
                    base['result'] = ''.join(tokens)
                elif actual_output:
                    base['result'] = actual_output
            return base

        # 2. 尝试直接解析 raw_data 为单个 JSON
        if raw_data:
            try:
                parsed = _json.loads(raw_data) if isinstance(raw_data, str) else raw_data
                if isinstance(parsed, dict):
                    parsed['__raw_lines__'] = [parsed]
                    return parsed
            except Exception:
                pass

        # 3. Fallback: 解析 raw_response
        if raw_response:
            try:
                parsed = _json.loads(raw_response) if isinstance(raw_response, str) else {}
                if isinstance(parsed, dict):
                    parsed['__raw_lines__'] = [parsed]
                    return parsed
            except Exception:
                pass

        # 4. 最终 fallback
        fallback = {"result": actual_output}
        fallback['__raw_lines__'] = [fallback]
        return fallback

    def _translate_output_to_cn(self, text: str) -> str:
        """将非中文输出翻译为中文；失败时返回空字符串（不阻断主流程）。"""
        src = _safe_str(text)
        if not src:
            return ""
        if _contains_chinese(src):
            return src

        enabled = str(os.getenv("ENABLE_ACTUAL_OUTPUT_CN", "1")).strip().lower()
        if enabled in ("0", "false", "off", "no"):
            return ""

        try:
            api_key = os.getenv("COMPATIBLE_API_KEY")
            base_url = os.getenv("COMPATIBLE_BASE_URL")
            model_name = os.getenv("COMPATIBLE_MODEL", "qwen3-max")
            if not api_key:
                return ""

            client = openai.OpenAI(api_key=api_key, base_url=base_url)
            prompt = (
                "请将以下文本翻译为简体中文。仅返回翻译结果，不要添加解释。\n\n"
                f"原文：{src}"
            )
            resp = client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": "你是专业翻译助手。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0,
            )
            translated = _safe_str(resp.choices[0].message.content)
            return translated
        except Exception as e:
            print(f"[actual_output_cn] translate failed: {e}")
            return ""

    def _ensure_cn_reason(self, reason: str) -> str:
        """确保评分理由是中文；若是英文则翻译一次，失败则返回原文。"""
        src = _safe_str(reason)
        if not src:
            return src
        if _contains_chinese(src):
            return src
        translated = self._translate_output_to_cn(src)
        return translated if translated else src

    def run_case(self, case_data: Dict[str, Any], api_name: str = "Skills", execution_mode: str = "full", should_stop=None) -> Dict[str, Any]:
        """Runs a single test case and returns the result.
        
        execution_mode: "semantic" | "assertion" | "full"
        """
        input_text = case_data.get("input")
        expected_output = case_data.get("expected_output")
        context = case_data.get("retrieval_context")
        
        # Sanitize input_text - handle NaN and convert to string
        # Check for various NaN types: None, float NaN, numpy NaN, string 'nan'
        def is_nan_value(val):
            if val is None:
                return True
            if isinstance(val, float):
                try:
                    return pd.isna(val)
                except:
                    return val != val  # NaN != NaN is True
            if isinstance(val, str) and val.lower() in ('nan', 'none', ''):
                return True
            return False
        
        if is_nan_value(input_text):
            return {"error": "Empty input", "id": case_data.get("id")}
        input_text = str(input_text)
        
        # Sanitize expected_output - handle NaN and convert to string
        if is_nan_value(expected_output):
            expected_output = "N/A"
        else:
            expected_output = str(expected_output)
        
        # Validate/Sanitize retrieval_context
        if context is None:
            context = []
        elif isinstance(context, float): # Handle NaN
             context = []
        elif isinstance(context, str):
             if context.strip():
                 context = [context] # Convert single string to list
             else:
                 context = []
        elif not isinstance(context, list):
             context = [] # Fallback for other types
             
        # Ensure all items in list are strings
        context = [str(c) for c in context if c is not None]
        
        if not input_text.strip():
             return {"error": "Empty input", "id": case_data.get("id")}

        # Initialize variables to avoid UnboundLocalError if API call fails
        thinking_process = None
        inform_base = None
        raw_data = None
        raw_response = None
        ttft = 0.0
        
        # Call API
        try:
            start_time = time.time()
            raw_response = _call_chat_with_retry(input_text, api_name=api_name)
            end_time = time.time()
            latency = end_time - start_time
            
            # Try to parse as structured JSON (with thinking process)
            try:
                import json
                resp_data = json.loads(raw_response)
                if isinstance(resp_data, dict) and "result" in resp_data:
                    actual_output = resp_data["result"]
                    thinking_process = resp_data.get("thinking")
                    inform_base = resp_data.get("inform_base")
                    raw_data = resp_data.get("raw")
                    ttft = float(resp_data.get("ttft", 0.0))
                else:
                    actual_output = raw_response
            except Exception:
                actual_output = raw_response
        except Exception as e:
            actual_output = f"Error calling API: {str(e)}"
            latency = 0.0

        is_error = actual_output.startswith("Error") or actual_output.startswith("❌ SERVER DETAIL") or "Error calling API:" in actual_output

        # ─── 翻译 Actual Output 为中文（非中文时） ───
        actual_output_cn = "" if is_error else self._translate_output_to_cn(actual_output)

        # ─── 准备断言和语义评分的数据 ───
        assertion_refs = case_data.get("assertions")  # JSONB list from DB
        # 兼容字符串格式（从 DataFrame to_dict 可能序列化为 str）
        if isinstance(assertion_refs, str):
            try:
                import json as _json_parse
                assertion_refs = _json_parse.loads(assertion_refs)
            except Exception:
                assertion_refs = None
        
        run_assertions = execution_mode in ("assertion", "full") and assertion_refs and not is_error
        run_semantic = execution_mode in ("semantic", "full") and not is_error

        test_case = LLMTestCase(
            input=input_text,
            actual_output=actual_output,
            expected_output=expected_output,
            retrieval_context=context if context else None
        )

        # ─── 并行执行断言引擎和语义评分 ───
        import concurrent.futures

        def _run_assertion_engine():
            """在线程池中运行断言引擎"""
            try:
                from app.validators.engine import AssertionEngine
                _response_for_assert = self._extract_assertion_response(raw_data, raw_response, actual_output)
                engine = AssertionEngine()
                engine_result = engine.run(_response_for_assert, assertion_refs)
                return {
                    "mode": execution_mode,
                    "passed": engine_result.passed,
                    "score": engine_result.score,
                    "total": engine_result.total,
                    "passed_count": engine_result.passed_count,
                    "results": [
                        {"id": r.component_id, "name": r.component_name,
                         "passed": r.passed, "message": r.message}
                        for r in engine_result.results
                    ]
                }
            except Exception as e:
                return {
                    "mode": execution_mode,
                    "passed": False,
                    "score": 0,
                    "total": 0,
                    "passed_count": 0,
                    "results": [{"id": "?", "name": "engine_error", "passed": False, "message": str(e)}]
                }

        def _run_semantic():
            """在线程池中运行语义评分"""
            async def _run_semantic_async(tc, has_context, correctness_m, faithfulness_m):
                """运行语义评分（async）"""
                if correctness_m is None:
                    return (0.0, "服务器未加载 DeepEval GEval 指标，评分已跳过。", None, None, False)

                await correctness_m.a_measure(tc)
                correctness_score = correctness_m.score
                correctness_reason = self._ensure_cn_reason(correctness_m.reason)

                # 在两个 metric 之间检查 stop：若已请求停止，跳过 faithfulness
                if should_stop and should_stop():
                    return (correctness_score, correctness_reason, None, "已在忠实度检查前取消。", (correctness_score >= 0.5))

                faith_score = None
                faith_reason = None
                if has_context and faithfulness_m is not None:
                    try:
                        await faithfulness_m.a_measure(tc)
                        faith_score = faithfulness_m.score
                        faith_reason = self._ensure_cn_reason(faithfulness_m.reason)
                    except Exception as e:
                        faith_reason = f"忠实度检查失败：{str(e)}"

                if faith_score is not None:
                    combined_score = (correctness_score + faith_score) / 2
                else:
                    combined_score = correctness_score
                    
                return (
                    combined_score,
                    correctness_reason,
                    faith_score,
                    faith_reason,
                    (combined_score >= 0.5)
                )
            
            try:
                return asyncio.run(_run_semantic_async(
                    test_case, bool(context), self.correctness_metric, self.faithfulness_metric
                ))
            except Exception as e:
                return (0.0, f"评分计算失败：{str(e)}", None, None, False)

        # 并行执行
        assertion_detail = None
        score, reason, faith_score, faith_reason, passed = 0.0, "发生错误，评分已跳过。", None, None, False

        # 纯评估耗时：仅统计断言引擎 + 语义评分的执行时间（不含被测服务响应耗时）
        eval_start_time = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            futures = {}
            
            if run_assertions:
                futures['assertion'] = executor.submit(_run_assertion_engine)
            if run_semantic:
                futures['semantic'] = executor.submit(_run_semantic)

            # 等待结果
            for name, future in futures.items():
                try:
                    result = future.result(timeout=300)  # 5分钟超时
                    if name == 'assertion':
                        assertion_detail = result
                    else:
                        score, reason, faith_score, faith_reason, passed = result
                    # 收到取消信号立即短路后续 futures，避免继续等待
                    if should_stop and should_stop():
                        break
                except concurrent.futures.TimeoutError:
                    if name == 'assertion':
                        assertion_detail = {"passed": False, "score": 0, "total": 0, "passed_count": 0, 
                                          "results": [{"id": "?", "name": "timeout", "passed": False, "message": "Assertion engine timeout"}]}
                    else:
                        score, reason, passed = 0.0, "语义评分超时", False
                except Exception as e:
                    if name == 'assertion':
                        assertion_detail = {"passed": False, "score": 0, "total": 0, "passed_count": 0,
                                          "results": [{"id": "?", "name": "error", "passed": False, "message": str(e)}]}
                    else:
                        score, reason, passed = 0.0, f"语义评分错误：{e}", False

        # ─── 综合 passed 判定 ───
        if execution_mode == "assertion":
            passed = assertion_detail["passed"] if assertion_detail else True
        elif execution_mode == "full" and assertion_detail:
            passed = passed and assertion_detail["passed"]
        # semantic mode: passed 已经在上面计算好了

        eval_latency = round(time.time() - eval_start_time, 3)

        return {
            "case_id": case_data.get("id"),
            "input": input_text,
            "input_cn": case_data.get("input_cn") or "",
            "actual_output": actual_output,
            "actual_output_cn": actual_output_cn,
            "expected_output": expected_output,
            "expected_output_cn": case_data.get("expected_output_cn") or "",
            "description": case_data.get("description") or "",
            "tags": case_data.get("tags") or [],
            "retrieval_context": ", ".join(context) if isinstance(context, list) else str(context or ""),
            "score": score,
            "reason": reason,
            "faithfulness_score": faith_score,
            "faithfulness_reason": faith_reason,
            "passed": passed,
            "thinking": thinking_process,
            "inform_base": inform_base,
            "raw": raw_data,
            "latency": latency,
            "eval_latency": eval_latency,
            "ttft": ttft,
            "type": "single",
            "assertion_detail": assertion_detail,
            "category": case_data.get("category"),
            "priority": case_data.get("priority"),
            "module": case_data.get("module"),
            "validation": _stringify_field(case_data.get("validation")),
            "overall_criteria": _stringify_field(case_data.get("overall_criteria")),
        }

    def run_batch(self, cases: List[Dict[str, Any]], api_name: str = "Skills", on_step_complete=None, should_stop=None, execution_mode: str = "full", max_workers: int = 1) -> List[Dict[str, Any]]:
        import concurrent.futures
        import threading

        # 执行前检查并刷新 Portal IM (UAT) token 池（仅 UAT 接口、token 即将过期时触发）
        # 刷新失败只记录日志，不阻断测试执行
        try:
            from app.services.portal_token_refresh_service import refresh_before_run
            refresh_before_run(api_name)
        except Exception as exc:
            print(f"[portal-token] 自动刷新跳过: {exc}", flush=True)

        results = []
        
        # Group cases by ID to handle split multi-turn cases (rows with same ID)
        grouped_cases = {}
        single_cases = []
        
        for case in cases:
            case_id = case.get("id")
            case_type = case.get("type")
            
            # If explicitly multi_turn, group them
            if case_type == "multi_turn":
                if case_id not in grouped_cases:
                    grouped_cases[case_id] = []
                grouped_cases[case_id].append(case)
            else:
                single_cases.append(case)
        
        # 预先把每个多轮组构建成独立任务对象（不同会话之间无上下文依赖，可并行）
        multi_turn_tasks = []
        for case_id, group in grouped_cases.items():
            try:
                group.sort(key=lambda x: int(x.get("turn_index", 0)) if str(x.get("turn_index", "0")).isdigit() else 999)
            except Exception:
                pass
            base_case = group[0].copy()
            conversation_turns = []
            for i, row in enumerate(group):
                conversation_turns.append({
                    "turn": row.get("turn_index", i + 1),
                    "user": row.get("input", ""),
                    "user_cn": row.get("input_cn", ""),
                    "expected": row.get("expected_output", ""),
                    "expected_cn": row.get("expected_output_cn", ""),
                    "validation": row.get("validation", {"type": "semantic", "threshold": 0.5}),
                    "retrieval_context": row.get("retrieval_context", []),
                    "case_id": case_id,
                })
            base_case["conversation"] = conversation_turns
            base_case["turn_index"] = None
            base_case["input"] = group[0].get("input", "")
            multi_turn_tasks.append(base_case)

        # 统一任务列表：单轮 + 多轮会话，一起交给同一个线程池并发
        tasks = [("single", c) for c in single_cases] + [("multi", c) for c in multi_turn_tasks]
        total_tasks = len(tasks)
        completed_tasks = 0
        completed_lock = threading.Lock()

        def _run_single_case_safe(case):
            """Wrapper: check stop before start, catch exceptions to avoid poisoning the pool."""
            if should_stop and should_stop():
                return None
            try:
                return self.run_case(case, api_name=api_name, execution_mode=execution_mode, should_stop=should_stop)
            except Exception as e:
                # 兜底：单个 case 失败不能拖垮整个池
                return {
                    "case_id": case.get("id"),
                    "turn_index": case.get("turn_index"),
                    "input": case.get("input", ""),
                    "input_cn": case.get("input_cn", ""),
                    "expected_output": case.get("expected_output", ""),
                    "expected_output_cn": case.get("expected_output_cn", ""),
                    "description": case.get("description", ""),
                    "tags": case.get("tags", []),
                    "actual_output": "",
                    "actual_output_cn": "",
                    "retrieval_context": "",
                    "score": 0,
                    "reason": f"执行异常：{e}",
                    "passed": False,
                    "thinking": "",
                    "inform_base": "",
                    "raw": "",
                    "latency": 0,
                    "ttft": 0,
                    "type": "single",
                    "assertion_detail": None,
                    "category": case.get("category"),
                    "priority": case.get("priority"),
                    "module": case.get("module"),
                    "validation": _stringify_field(case.get("validation")),
                    "overall_criteria": _stringify_field(case.get("overall_criteria")),
                }

        def _run_multi_turn_case_safe(case):
            """多轮会话执行兜底：会话内多轮保持串行，会话之间由线程池并发。"""
            if should_stop and should_stop():
                return None
            try:
                return self.run_multi_turn_case(case, api_name=api_name, should_stop=should_stop)
            except Exception as e:
                return {
                    "case_id": case.get("id"),
                    "type": "multi_turn",
                    "error": f"执行异常：{e}",
                    "passed": False,
                    "score": 0,
                }

        def _run_task(task):
            """按任务类型分发到单轮或多轮执行。"""
            kind, case = task
            if kind == "multi":
                return _run_multi_turn_case_safe(case)
            return _run_single_case_safe(case)

        # 并发执行：max_workers > 1 且任务多于 1 个时走线程池；否则串行
        if max_workers and max_workers > 1 and len(tasks) > 1:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="run_case",
            ) as pool:
                futures = {pool.submit(_run_task, t): t for t in tasks}
                try:
                    for fut in concurrent.futures.as_completed(futures):
                        if should_stop and should_stop():
                            for f in futures:
                                f.cancel()
                            break
                        res = fut.result()
                        if res is None:
                            continue
                        results.append(res)
                        with completed_lock:
                            completed_tasks += 1
                            idx = completed_tasks
                        if on_step_complete:
                            try:
                                on_step_complete(res, idx, total_tasks)
                            except Exception:
                                pass
                except Exception:
                    for f in futures:
                        f.cancel()
                    raise
        else:
            for task in tasks:
                if should_stop and should_stop():
                    break
                res = _run_task(task)
                if res is None:
                    continue
                results.append(res)
                completed_tasks += 1
                if on_step_complete:
                    on_step_complete(res, completed_tasks, total_tasks)

        return results
    
    def run_multi_turn_case(self, case_data: Dict[str, Any], api_name: str = "Skills", should_stop=None) -> Dict[str, Any]:
        """Runs a multi-turn conversation test case using ConversationalGEval for overall scoring.
        
        Args:
            case_data: Test case with 'conversation' array containing turns
            api_name: Which API to use
            
        Returns:
            Dict with turn-by-turn results and overall score from ConversationalGEval
        """
        import uuid
        import json
        
        conversation = case_data.get("conversation", [])
        if not conversation:
            return {"error": "No conversation turns defined", "case_id": case_data.get("id")}
        
        # Generate shared IDs for all turns in this conversation
        user_id = str(uuid.uuid4())
        session_id = str(uuid.uuid4())[:8]
        
        turn_results = []
        has_error = False
        error_msg = ""
        
        # Phase 1: Execute all API calls and collect responses
        for turn in conversation:
            if should_stop and should_stop():
                break
            turn_num = turn.get("turn", len(turn_results) + 1)
            user_message = turn.get("user", "")
            user_cn = _safe_str(turn.get("user_cn", ""))
            expected = turn.get("expected", "")
            expected_cn = _safe_str(turn.get("expected_cn", ""))
            context = turn.get("retrieval_context", case_data.get("retrieval_context", []))

            if not user_message:
                turn_results.append({
                    "turn": turn_num,
                    "user": "",
                    "user_cn": user_cn,
                    "expected": expected,
                    "expected_cn": expected_cn,
                    "actual": "",
                    "error": "Empty user message",
                    "retrieval_context": "",
                    "latency": 0,
                    "eval_latency": 0,
                    "ttft": 0
                })
                continue
            
            # Call API with shared session
            turn_thinking = None
            turn_inform_base = None
            turn_raw_data = None
            ttft = 0.0
            turn_latency = 0.0
            
            try:
                start_time = time.time()
                actual_output = _call_chat_with_retry(
                    user_message, 
                    api_name=api_name,
                    user_id=user_id,
                    session_id=session_id
                )
                end_time = time.time()
                turn_latency = end_time - start_time
                
                # Parse thinking process if available
                try:
                    resp_data = json.loads(actual_output)
                    if isinstance(resp_data, dict) and "result" in resp_data:
                        actual_output = resp_data["result"]
                        turn_thinking = resp_data.get("thinking")
                        turn_inform_base = resp_data.get("inform_base")
                        turn_raw_data = resp_data.get("raw")
                        ttft = float(resp_data.get("ttft", 0.0))
                except Exception:
                    pass

            except Exception as e:
                actual_output = f"Error calling API: {str(e)}"
            
            # Check if this is an error response
            is_error = actual_output.startswith("Error") or actual_output.startswith("❌ SERVER DETAIL") or "Error calling API:" in actual_output
            actual_output_cn = "" if is_error else self._translate_output_to_cn(actual_output)

            if is_error:
                has_error = True
                error_msg = actual_output
                turn_results.append({
                    "turn": turn_num,
                    "user": user_message,
                    "user_cn": user_cn,
                    "expected": expected,
                    "expected_cn": expected_cn,
                    "actual": actual_output,
                    "actual_cn": "",
                    "error": actual_output,
                    "retrieval_context": ", ".join(context) if isinstance(context, list) else str(context or ""),
                    "thinking": turn_thinking,
                    "inform_base": turn_inform_base,
                    "raw": turn_raw_data,
                    "latency": turn_latency,
                    "eval_latency": 0,
                    "ttft": ttft
                })
                break  # Stop on error

            turn_results.append({
                "turn": turn_num,
                "user": user_message,
                "user_cn": user_cn,
                "expected": expected,
                "expected_cn": expected_cn,
                "actual": actual_output,
                "actual_cn": actual_output_cn,
                "retrieval_context": ", ".join(context) if isinstance(context, list) else str(context or ""),
                "thinking": turn_thinking,
                "inform_base": turn_inform_base,
                "raw": turn_raw_data,
                "latency": turn_latency,
                "eval_latency": 0,
                "ttft": ttft
            })
        
        num_turns = len(conversation)
        input_text = case_data.get("input")  # First turn input as representative
        
        # Phase 2: If error occurred, return error result without scoring
        if has_error:
            # 拼接各turn的actual_cn作为整体actual_output_cn
            _multi_actual_cn = "\n".join(
                f"T{t.get('turn', i+1)}: {t.get('actual_cn', '')}"
                for i, t in enumerate(turn_results) if t.get("actual_cn")
            )
            return {
                "case_id": case_data.get("id"),
                "input": input_text,
                "input_cn": case_data.get("input_cn") or "",
                "actual_output": "",
                "actual_output_cn": _multi_actual_cn,
                "expected_output": case_data.get("expected_output") or "",
                "expected_output_cn": case_data.get("expected_output_cn") or "",
                "description": case_data.get("description") or "",
                "tags": case_data.get("tags") or [],
                "type": "multi_turn",
                "total_turns": num_turns,
                "passed_turns": 0,
                "success_rate": 0,
                "score": 0,
                "reason": f"API 调用失败，跳过评分: {error_msg[:100]}",
                "overall_score": 0,
                "passed": False,
                "latency": sum(t.get("latency", 0) for t in turn_results),
                "ttft": sum(t.get("ttft", 0) for t in turn_results),
                "turns": turn_results,
                "user_id": user_id,
                "session_id": session_id,
                "error": error_msg,
                "category": case_data.get("category"),
                "priority": case_data.get("priority"),
                "module": case_data.get("module"),
                "validation": _stringify_field(case_data.get("validation")),
                "overall_criteria": _stringify_field(case_data.get("overall_criteria")),
            }
        
        # Phase 3: Build ConversationalTestCase and evaluate with ConversationalGEval
        overall_score = 0.0
        overall_reason = ""
        overall_passed = False
        
        # 纯评估耗时：仅统计 ConversationalGEval 整体评分时间（不含被测服务响应耗时）
        eval_start_time = time.time()
        
        # Check if ConversationalTestCase and Turn are available
        if ConversationalTestCase is not None and Turn is not None and self.conversational_metric is not None:
            try:
                # Build Turn list for ConversationalTestCase
                turns_for_eval = []
                expected_outcomes = []
                for t in turn_results:
                    user_msg = _safe_str(t.get("user"))
                    actual_msg = _safe_str(t.get("actual"))
                    expected_msg = _safe_str(t.get("expected"))
                    if user_msg:
                        turns_for_eval.append(Turn(role="user", content=user_msg))
                    if actual_msg:
                        turns_for_eval.append(Turn(role="assistant", content=actual_msg))
                    if expected_msg:
                        expected_outcomes.append(expected_msg)
                
                # Create ConversationalTestCase
                scenario = _safe_str(case_data.get("description")) or "多轮对话测试"
                expected_outcome = "; ".join(expected_outcomes) if expected_outcomes else "助手应给出正确回复"
                
                convo_test_case = ConversationalTestCase(
                    scenario=scenario,
                    expected_outcome=expected_outcome,
                    turns=turns_for_eval
                )
                
                # Evaluate with ConversationalGEval (single LLM call for entire conversation)
                async def eval_conversation():
                    await self.conversational_metric.a_measure(convo_test_case)
                    return self.conversational_metric.score, self._ensure_cn_reason(self.conversational_metric.reason)
                
                overall_score, overall_reason = asyncio.run(eval_conversation())
                overall_passed = overall_score >= 0.5
                
            except Exception as e:
                overall_score = 0.0
                overall_reason = f"多轮评分失败：{str(e)}"
                overall_passed = False
        else:
            # Fallback: ConversationalGEval not available
            overall_reason = "服务器未加载 ConversationalGEval，多轮评分已跳过。"
            overall_passed = False
        
        # 拼接各turn的actual_cn作为整体actual_output_cn
        _multi_actual_cn = "\n".join(
            f"T{t.get('turn', i+1)}: {t.get('actual_cn', '')}"
            for i, t in enumerate(turn_results) if t.get("actual_cn")
        )
        # 拼接各turn的actual_output作为整体actual_output
        _multi_actual = "\n".join(
            f"T{t.get('turn', i+1)}: {t.get('actual', '')}"
            for i, t in enumerate(turn_results) if t.get("actual")
        )
        # 整体评分完成后计算纯评估耗时，赋给最后一轮
        total_eval_latency = round(time.time() - eval_start_time, 3)
        if turn_results:
            turn_results[-1]["eval_latency"] = total_eval_latency
        return {
            "case_id": case_data.get("id"),
            "input": input_text,
            "input_cn": case_data.get("input_cn") or "",
            "actual_output": _multi_actual,
            "actual_output_cn": _multi_actual_cn,
            "expected_output": case_data.get("expected_output") or "",
            "expected_output_cn": case_data.get("expected_output_cn") or "",
            "description": case_data.get("description") or "",
            "tags": case_data.get("tags") or [],
            "type": "multi_turn",
            "total_turns": num_turns,
            "passed_turns": num_turns if overall_passed else 0,
            "success_rate": 1.0 if overall_passed else 0.0,
            "score": overall_score,
            "reason": overall_reason,
            "overall_score": overall_score,
            "passed": overall_passed,
            "latency": sum(t.get("latency", 0) for t in turn_results),
            "ttft": sum(t.get("ttft", 0) for t in turn_results),
            "turns": turn_results,
            "user_id": user_id,
            "session_id": session_id,
            "category": case_data.get("category"),
            "priority": case_data.get("priority"),
            "module": case_data.get("module"),
            "validation": _stringify_field(case_data.get("validation")),
            "overall_criteria": _stringify_field(case_data.get("overall_criteria")),
        }
