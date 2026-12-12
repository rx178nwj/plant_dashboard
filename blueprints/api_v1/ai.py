"""観察メモ（音声を文字にしたもの）を Claude で観察記録の項目に変換する。"""
import json
import logging
from datetime import date

import anthropic

from .errors import ApiError

logger = logging.getLogger(__name__)

_BOOL_FIELDS = {
    'event_new_bud': '芽が出た・新しい成長点が見えた',
    'event_leaves_dropped': '葉が落ちた・枯れ落ちた',
    'event_flower_stem': '花茎・花芽の茎が出てきた',
    'event_flowering': '花が咲いた・開花した',
    'event_offset_pup': '子株・脇芽・ランナーが出た',
    'watered': '水やりをした',
    'fertilized': '肥料を与えた',
    'repotted': '植え替えをした',
    'pruned': '剪定・トリミングをした',
}

_NULLABLE_STRING = {'anyOf': [{'type': 'string'}, {'type': 'null'}]}

OUTPUT_SCHEMA = {
    'type': 'object',
    'properties': {
        **{name: {'type': 'boolean'} for name in _BOOL_FIELDS},
        'pest_detected': _NULLABLE_STRING,
        'notes': _NULLABLE_STRING,
        'observed_on': _NULLABLE_STRING,
    },
    'required': [*_BOOL_FIELDS, 'pest_detected', 'notes', 'observed_on'],
    'additionalProperties': False,
}

SYSTEM_PROMPT = (
    "あなたは植物の観察メモを、観察記録の項目に整理する担当です。"
    "メモは音声を文字にしたものなので、聞き間違いや言い直しが混ざることがあります。\n\n"
    "項目:\n"
    + "\n".join(f"- {name}: {desc}なら true" for name, desc in _BOOL_FIELDS.items())
    + "\n- pest_detected: 見つけた害虫の名前（日本語）。いなければ null"
    "\n- notes: 上の項目で表せない観察内容を、短い日本語でまとめたもの。無ければ null"
    "\n- observed_on: メモが今日以外の日のこと（「昨日」「3日前」など）を述べていれば、その日付（YYYY-MM-DD）。"
    "今日のことか、日付が分からなければ null\n\n"
    "メモに書かれていないことは推測せず false または null にしてください。"
)


def parse_observation_text(text, *, api_key, model, today, plant_label=None):
    """文章を解析して観察記録の下書き（dict）を返す。失敗したら ApiError を投げる。"""
    if not api_key:
        raise ApiError(503, 'ai_not_configured', 'サーバーに ANTHROPIC_API_KEY が設定されていません。')

    lines = [f"今日の日付: {today.isoformat()}"]
    if plant_label:
        lines.append(f"対象の植物: {plant_label}")
    lines.append(f"観察メモ:\n{text}")

    client = anthropic.Anthropic(api_key=api_key, timeout=60.0, max_retries=1)
    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=4096,
            betas=['server-side-fallback-2026-07-01'],
            fallbacks='default',
            output_config={
                'effort': 'low',
                'format': {'type': 'json_schema', 'schema': OUTPUT_SCHEMA},
            },
            system=SYSTEM_PROMPT,
            messages=[{'role': 'user', 'content': "\n".join(lines)}],
        )
    except anthropic.AuthenticationError:
        logger.error("Anthropic authentication failed; check ANTHROPIC_API_KEY.")
        raise ApiError(502, 'ai_unavailable', 'AI サービスの認証に失敗しました。')
    except anthropic.RateLimitError:
        raise ApiError(502, 'ai_unavailable', 'AI サービスが混み合っています。しばらくしてから再度お試しください。')
    except anthropic.APIStatusError as e:
        logger.error(f"Anthropic API error ({e.status_code}): {e.message}")
        raise ApiError(502, 'ai_unavailable', 'AI サービスの呼び出しに失敗しました。')
    except anthropic.APIConnectionError as e:
        logger.error(f"Anthropic connection error: {e}")
        raise ApiError(502, 'ai_unavailable', 'AI サービスに接続できませんでした。')

    if response.stop_reason == 'refusal':
        logger.warning(f"Observation parse refused: {getattr(response, 'stop_details', None)}")
        raise ApiError(502, 'ai_unavailable', 'AI がこのメモを解析できませんでした。')

    text_block = next((b.text for b in response.content if b.type == 'text'), None)
    try:
        parsed = json.loads(text_block or '')
    except ValueError:
        logger.error(f"Observation parse returned invalid JSON (stop_reason={response.stop_reason}).")
        raise ApiError(502, 'ai_unavailable', 'AI の応答を読み取れませんでした。')

    return normalize_draft(parsed)


def normalize_draft(parsed):
    """AI の出力を ObservationDraft の項目に揃える（型が違う値は安全な値に置き換える）。"""
    draft = {name: parsed.get(name) is True for name in _BOOL_FIELDS}
    for name in ('pest_detected', 'notes'):
        value = parsed.get(name)
        draft[name] = value.strip() or None if isinstance(value, str) else None
    observed_on = parsed.get('observed_on')
    try:
        draft['observed_on'] = date.fromisoformat(observed_on).isoformat() if observed_on else None
    except (TypeError, ValueError):
        draft['observed_on'] = None
    return draft
