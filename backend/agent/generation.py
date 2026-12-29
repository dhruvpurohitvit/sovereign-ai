"""Choosing a model, building its messages and turning its reply into an answer."""

import base64
import mimetypes
import os
import re

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from backend.agent.state import AgentState
from backend.context import build_messages
from backend.contracts import ContextSegment, ToolContext
from backend.db import db
from backend.logger import get_logger
from backend.model_manager import model_manager
from backend.rag_engine import query_rag
from backend.tools.chat_tools import table_segments
from backend.websearch import chat as web_chat

log = get_logger("agent.generation")

BASE_RULES = """You are the local assistant for Sovereign AI Workbench. You operate completely locally.

RULES:
- Do not claim internet access.
- Do not use external APIs.
"""

CHAT_RULES = """
Answer naturally and clearly.

Do not generate executable source code unless
the user explicitly requests programming help.
"""

CODE_RULES = """
The user is requesting programming help.

If code is requested, return ONLY valid source code.

Do not include:
- markdown fences
- explanations before the code
- explanations after the code

Generate complete executable code when appropriate.
"""

CODE_BLOCK = re.compile(
    r"```(?:python|py|javascript|java|js|cpp|c\+\+|c)?[ \t\r]*\n(.*?)```", re.DOTALL | re.IGNORECASE)
# Closed blocks go first, then one that is still open. In one pass, removing a block could leave a new tag behind.
REASONING = re.compile(r"<think>.*?</think>", re.DOTALL)
OPEN_REASONING = re.compile(r"<think>.*", re.DOTALL)

MAX_HISTORY_MESSAGE = 3000  # characters kept of one earlier message


class Generation:

    # ------------------------------------------------------------ text helpers

    def _encode_image(self, file_path: str) -> str:
        """The file as a data URL."""
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Image file not found: {file_path}")
        # known bug: the type is not checked, so a file that is no image is encoded too.
        mime = mimetypes.guess_type(file_path)[0] or "image/png"
        with open(file_path, "rb") as image:
            return f"data:{mime};base64,{base64.b64encode(image.read()).decode('ascii')}"

    def _clean_code(self, text: str) -> str:
        """The first fenced code block, or the whole text when there is none."""
        # known bug: blocks with another language tag, or without a closing fence, keep their fences.
        block = CODE_BLOCK.search(text or "")
        return (block.group(1) if block else text or "").strip()

    @staticmethod
    def strip_thinking(text: str) -> str:
        """Remove the model's <think> notes, also when they are still being written."""
        # known bug: nested, unopened or differently spelled tags are not recognised.
        return OPEN_REASONING.sub("", REASONING.sub("", text or "")).strip()

    # ----------------------------------------------------------------- history

    def _history_messages(self, session_id: str, turns: int = 12, budget_chars: int = 8000) -> list:
        """The latest messages of the chat, oldest first, as many as fit in the budget."""
        try:
            # known bug: `turns` counts database rows, including the tool rows that are skipped below.
            rows = db.get_recent_messages(session_id, limit=turns)
        except Exception as error:
            log.warning(f"Could not read the chat history: {error}")
            return []
        kinds = {"user": HumanMessage, "assistant": AIMessage}
        messages = []
        for row in reversed(rows):
            if row["role"] not in kinds or not row["content"]:
                continue
            content = row["content"][:MAX_HISTORY_MESSAGE]
            budget_chars -= len(content)
            if budget_chars < 0:
                break
            messages.append(kinds[row["role"]](content=content))
        return messages[::-1]

    # -------------------------------------------------------------- generation

    def _generate(self, llm, messages, on_token=None) -> str:
        """
        The model's answer without its reasoning. With `on_token` the answer is also reported while it is
        written: ("text", piece) for visible text and ("thinking", "") once if the model reasons first.
        """
        if on_token is None:
            return self.strip_thinking(llm.invoke(messages).content)

        text, shown, announced = "", "", False
        for chunk in llm.stream(messages):
            if isinstance(chunk.content, str):
                text += chunk.content
            visible = self.strip_thinking(text)
            reasoning = chunk.additional_kwargs.get("reasoning_content") or ("<think>" in text and "</think>" not in text)
            if reasoning and not announced:
                announced = True
                on_token("thinking", "")
            # known bug: a <think> tag split over two pieces has shown its first half by now; the visible text
            # never starts with that again, so nothing more is reported.
            if len(visible) > len(shown) and visible.startswith(shown):
                on_token("text", visible[len(shown):])
                shown = visible
        return self.strip_thinking(text)

    def _system_text(self, state: AgentState, wants_code: bool) -> str:
        text = BASE_RULES + (CODE_RULES if wants_code else CHAT_RULES)
        user_prompt = (state.get("config") or {}).get("system_prompt")
        if user_prompt:
            text += f"\n\nUSER SYSTEM PROMPT:\n{user_prompt}\n"
        return text

    def _user_text(self, prompt: str, file_path: str | None) -> str:
        if not self.is_code_file(file_path):
            return prompt
        try:
            with open(file_path, encoding="utf-8") as file:
                code = file.read()
        except (OSError, UnicodeDecodeError) as error:
            # known bug: the model gets the error, with the server's path in it, as if it were the code.
            code = f"Could not read uploaded file: {error}"
        return f"{prompt}\n\nUPLOADED CODE:\n{code}" if code else prompt

    @staticmethod
    def _documents(state: AgentState) -> list[ContextSegment]:
        """What the search found in the person's documents. Whoever wrote a document may have hidden orders in it."""
        found = state.get("rag_context")
        return [ContextSegment(found, "document:passages found for this question", tainted=True)] if found else []

    def _tables(self, state: AgentState) -> list[ContextSegment]:
        """What the chat's CSV files are called and which columns they have, for a person who may use files."""
        owner = db.get_session_owner(state["session_id"])
        if not owner or (state.get("config") or {}).get("allow_files", True) is False:
            return []
        return table_segments(ToolContext(owner, state["session_id"]), state["prompt"], state.get("file_path"))

    # ------------------------------------------------------------------- nodes

    def rag_node(self, state: AgentState):
        try:
            owner = db.get_session_owner(state["session_id"])
            return {"rag_context": query_rag(state["prompt"], owner=owner, top_k=3)}
        except Exception:
            # known bug: the failure is not logged, and the model gets this sentence as document text.
            return {"rag_context": "No relevant local RAG context available."}

    def router_node(self, state: AgentState):
        model = (state.get("config") or {}).get("model_id")
        if not model or model == "auto":
            model = self.router.route(state["prompt"], state.get("file_path"))
        log.info(f"Using model {model}")
        return {"selected_model": model}

    def llm_node(self, state: AgentState):
        prompt, file_path = state["prompt"], state.get("file_path")
        config = state.get("config") or {}
        wants_code = self.is_code_request(prompt) or self.is_execution_request(prompt)
        llm = model_manager.get_llm(
            state["selected_model"],
            temperature=config.get("temperature", 0.0),
            num_ctx=config.get("num_ctx", 8192),
            think=bool(config.get("think")),
        )
        messages = [SystemMessage(content=self._system_text(state, wants_code)),
                    *self._history_messages(state["session_id"])]
        outside = [*web_chat.segments(state["session_id"]), *self._tables(state), *self._documents(state)]
        if outside:  # as data in a message of its own, never in the system message
            messages.append(HumanMessage(content=build_messages("", outside, [], "")[1]["content"]))

        if self.is_image_file(file_path):
            try:
                messages.append(HumanMessage(content=[
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": self._encode_image(file_path)},
                ]))
                answer = self._generate(llm, messages, config.get("on_token"))
            except Exception as error:
                # known bug: the error becomes the answer (and may be run as code) instead of failing the run.
                log.error(f"Image request failed: {error}")
                return {"generated_code": f"Unable to process uploaded image: {error}", "detected_language": ""}
        else:
            messages.append(HumanMessage(content=self._user_text(prompt, file_path)))
            answer = self._generate(llm, messages, config.get("on_token"))

        if not wants_code:
            return {"generated_code": answer, "detected_language": ""}
        # known bug: the live text has already shown the fences that are removed here.
        code = self._clean_code(answer)
        return {"generated_code": code, "detected_language": self.detect_language(prompt, code, file_path)}
