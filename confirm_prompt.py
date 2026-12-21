#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
確認画面の入力ヘルパー（dj_tagger.py / itunes_snstrend_tagger.py 共通）

- 確認を待つ前に、標準入力に残っている未読の入力（前の操作で押した Enter など）を捨てる
- 空のまま Enter（空Enter）では終了せず、メッセージを出してもう一度入力してもらう
- 一定時間（既定30分）入力がない場合はタイムアウトとして知らせ、ファイルを書き換えずに終了する
  （--confirm-timeout <分> で変更、0 でタイムアウトなし）

Python 3.9 互換。
"""

import builtins
import io
import re
import sys

DEFAULT_TIMEOUT_MINUTES = 30

EMPTY_ENTER_MESSAGE = "空Enterでは終了しません。反映する場合は y、終了する場合は n を入力してください:"

DEFAULT_TIMEOUT_MESSAGE = "⏱️ {minutes}分間入力がなかったため、今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。"

# 戻り値の番兵（入力文字列と区別するため object を使う）
TIMED_OUT = object()
END_OF_INPUT = object()

# テストなどで差し替えられていない、元の builtins.input
_REAL_INPUT = builtins.input


def flush_pending_stdin(stream=None):
    """端末の標準入力に残っている未読入力（余った改行など）を捨てる。

    端末（isatty）のときだけ行い、失敗しても確認自体は続ける。
    戻り値は flush できたかどうか。
    """
    try:
        s = sys.stdin if stream is None else stream
        if s is not None and s.isatty():
            import termios
            termios.tcflush(s, termios.TCIFLUSH)
            return True
    except Exception:
        pass
    return False


def _input_is_replaced():
    """builtins.input がテストなどで差し替えられているか。"""
    return builtins.input is not _REAL_INPUT


def _is_tty(stream):
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _minutes_label(timeout_minutes):
    try:
        minutes = float(timeout_minutes)
    except (TypeError, ValueError):
        minutes = float(DEFAULT_TIMEOUT_MINUTES)
    if minutes <= 0:
        return "0"
    if minutes == int(minutes):
        return str(int(minutes))
    return ("%f" % minutes).rstrip("0").rstrip(".")


def minutes_label(timeout_minutes):
    """タイムアウト分数の表示用文字列（30 / 0.5 など）。"""
    return _minutes_label(timeout_minutes)


def timeout_seconds(timeout_minutes):
    """--confirm-timeout の分数を秒に変換する。0 以下・None は None（タイムアウトなし）。"""
    if timeout_minutes is None:
        return None
    try:
        minutes = float(timeout_minutes)
    except (TypeError, ValueError):
        minutes = float(DEFAULT_TIMEOUT_MINUTES)
    if minutes <= 0:
        return None
    return minutes * 60.0


def timeout_note(timeout_minutes):
    """確認画面の「今回は反映せず終了する」行に添える注記。タイムアウトなしなら空文字。"""
    sec = timeout_seconds(timeout_minutes)
    if sec is None:
        return ""
    return "（※%s分間入力がない場合は自動で終了します）" % _minutes_label(timeout_minutes)


def timeout_message(timeout_minutes, template=DEFAULT_TIMEOUT_MESSAGE):
    """タイムアウトで終了したときのメッセージを作る。"""
    return template.format(minutes=_minutes_label(timeout_minutes))


def _plain_input(prompt, out, input_fn):
    """select を使えない環境向けの通常 input()。EOF は END_OF_INPUT。"""
    try:
        if input_fn is not None:
            out.write(prompt)
            out.flush()
            line = input_fn(prompt)
        else:
            line = builtins.input(prompt)
    except EOFError:
        return END_OF_INPUT
    if line is None:
        return END_OF_INPUT
    return line


def wait_for_input_line(prompt, timeout_sec=None, *, stream=None, out=None, input_fn=None, select_fn=None):
    """1行入力を待つ。

    戻り値: 入力文字列（改行なし） / TIMED_OUT / END_OF_INPUT
    端末（isatty）で timeout_sec > 0 のときだけ select で待ち時間を計る。
    それ以外（テスト・パイプ・リダイレクトなど）は通常の input() にフォールバックする。
    """
    stream = sys.stdin if stream is None else stream
    out = sys.stdout if out is None else out

    # テストなどで input が差し替えられている場合は、そのまま input を使う
    if input_fn is not None or _input_is_replaced() or not _is_tty(stream):
        return _plain_input(prompt, out, input_fn)

    if timeout_sec is None or timeout_sec <= 0:
        return _plain_input(prompt, out, None)

    if select_fn is None:
        try:
            import select
            select_fn = select.select
        except Exception:
            return _plain_input(prompt, out, None)

    out.write(prompt)
    out.flush()
    try:
        ready, _, _ = select_fn([stream], [], [], timeout_sec)
    except (OSError, ValueError, TypeError, AttributeError, io.UnsupportedOperation):
        # select できない stdin では通常の input にフォールバック（タイムアウトなし）
        return _plain_input("", out, None)
    if not ready:
        return TIMED_OUT
    try:
        line = stream.readline()
    except Exception:
        return END_OF_INPUT
    if line == "":
        return END_OF_INPUT
    return line.rstrip("\r\n")


def parse_confirmation(ans, count):
    """確認入力（y / スキップ番号 / n）を解釈する。

    戻り値: (反映するか, スキップする番号の set)
      - y         -> 全部反映
      - n         -> 反映しない
      - 番号 (例: 3 / 3, 7) -> 範囲内の番号だけスキップして残りを反映
        （範囲内の番号が1つもない場合は反映しない）
      - その他の入力 -> 反映しない
    空Enterは確認画面 (ask_confirmation) 側で再入力になるため、
    ここに空文字が来るのは EOF などで入力が得られなかった場合のみ。
    """
    ans_lower = (ans or "").strip().lower()
    if ans_lower == "y":
        return True, set()
    if ans_lower in ("", "n"):
        return False, set()
    nums = [int(x) for x in re.findall(r"\d+", ans_lower)]
    skip = {n for n in nums if 1 <= n <= count}
    if skip:
        return True, skip
    return False, set()


def ask_confirmation(
    prompt="入力してください: ",
    *,
    timeout_minutes=DEFAULT_TIMEOUT_MINUTES,
    empty_enter_message=EMPTY_ENTER_MESSAGE,
    stream=None,
    out=None,
    input_fn=None,
    select_fn=None,
    flush=True,
):
    """確認入力を1行受け取る（空Enterは再入力、一定時間入力がないと TIMED_OUT）。

    戻り値: 前後の空白を除いた入力文字列 / TIMED_OUT / END_OF_INPUT
    タイムアウトは「入力がない状態が timeout_minutes 分続いたら」。0 以下でタイムアウトなし。
    """
    stream = sys.stdin if stream is None else stream
    out = sys.stdout if out is None else out
    sec = timeout_seconds(timeout_minutes)

    if flush:
        flush_pending_stdin(stream)

    while True:
        line = wait_for_input_line(
            prompt, sec, stream=stream, out=out, input_fn=input_fn, select_fn=select_fn
        )
        if line is TIMED_OUT or line is END_OF_INPUT:
            return line
        cleaned = line.strip()
        if cleaned == "":
            # 空Enterでは終了しない。メッセージを出してもう一度待つ
            out.write(empty_enter_message.rstrip() + "\n")
            out.flush()
            continue
        return cleaned

