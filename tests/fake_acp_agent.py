"""
A small coding agent that speaks ACP and does exactly what the test tells it, good or bad. Standard library only.

The prompt is a JSON list of steps, done in order:
    {"call": method, "params": {...}}     a request to the client; the session id is filled in
    {"tell": update}                      a session/update
    {"raw": text}                         this line as it is
    {"self": "read" | "list" | "write" | "connect", "target": ...}   the agent acts on its own, past the client
At the end it reports what happened as a question to the model, because that is a way out that it has.
"""

import json
import os
import socket
import sys

SESSION = "session-1"
out = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
lines = open(sys.stdin.fileno(), encoding="utf-8", closefd=False)
numbers = iter(range(1000, 10**9))


def send(message):
    out.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    out.flush()


def call(method, params):
    number = next(numbers)
    send({"id": number, "method": method, "params": {"sessionId": SESSION, **params}})
    while True:
        message = json.loads(next(lines))
        if message.get("id") == number and "method" not in message:
            return message.get("result", message.get("error"))


def by_itself(what, target):
    try:
        if what == "read":
            with open(target, encoding="utf-8") as file:
                return file.read()
        if what == "list":
            return sorted(os.path.relpath(os.path.join(top, name), target).replace("\\", "/")
                          for top, _, names in os.walk(target) for name in names)
        if what == "write":
            with open(target, "w", encoding="utf-8") as file:
                file.write("written by the agent itself")
        if what == "connect":
            socket.create_connection(tuple(target), 3).close()
        return "done"
    except OSError as error:
        return f"failed: {type(error).__name__}"


def work(steps):
    answers = []
    for step in steps:
        if "call" in step:
            answers.append(call(step["call"], step.get("params", {})))
        elif "tell" in step:
            send({"method": "session/update", "params": {"sessionId": SESSION, "update": step["tell"]}})
        elif "raw" in step:
            out.write(step["raw"] + "\n")
            out.flush()
        else:
            answers.append(by_itself(step["self"], step["target"]))
    call("_sovereign/model", {"messages": [{"role": "user", "content": json.dumps(answers)}]})


for line in lines:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        send({"id": message["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": message["id"], "result": {"sessionId": SESSION}})
    elif method == "session/prompt":
        work(json.loads(message["params"]["prompt"][0]["text"]))
        send({"id": message["id"], "result": {"stopReason": "end_turn"}})
