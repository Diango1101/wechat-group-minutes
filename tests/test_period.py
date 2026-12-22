from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from wechat_minutes.app import Settings
from wechat_minutes.period import PeriodRunError, _coverage_note, _find_target, _messages, _read_stream, _validate_awards
from wechat_minutes.models import Message


class PeriodTests(unittest.TestCase):
    def test_group_aliases_map_sender_but_preserve_message_content(self) -> None:
        group = "Example Group"
        settings = Settings(
            input_dir=Path("inbox"), output_dir=Path("minutes"), database=Path("data.sqlite3"),
            groups=(group,), dimensions=("事件分类",), period_hours=24, poll_seconds=1,
            stable_seconds=0, llm_url="http://127.0.0.1:11434/api/chat", llm_model="fake",
            llm_timeout=5, allow_remote=False,
            group_sender_names=((group.casefold(), (("raw nickname one", "Member D"), ("raw nickname two", "Member D"))),),
        )
        original_content = "节目报道中提到了Member D"
        records = [
            {
                "ts": datetime(2026, 11, 9, 10, 0).timestamp(),
                "sender": "通讯录备注不应使用",
                "sender_nickname": alias,
                "sender_wxid": f"wxid_{alias}",
                "content": original_content,
            }
            for alias in ("Raw Nickname One", "Raw Nickname Two")
        ]

        messages = _messages(records, group, settings)

        self.assertEqual([message.sender for message in messages], ["Member D", "Member D"])
        self.assertEqual([message.content for message in messages], [original_content, original_content])

    def test_messages_use_wechat_nickname_and_never_contact_remark(self) -> None:
        group = "未维护映射的群"
        settings = Settings(
            input_dir=Path("inbox"), output_dir=Path("minutes"), database=Path("data.sqlite3"),
            groups=(group,), dimensions=("事件分类",), period_hours=24, poll_seconds=1,
            stable_seconds=0, llm_url="http://127.0.0.1:11434/api/chat", llm_model="fake",
            llm_timeout=5, allow_remote=False,
        )
        records = [{
            "ts": datetime(2026, 11, 9, 10, 0).timestamp(),
            "sender": "用户通讯录备注",
            "sender_nickname": "本人微信昵称",
            "sender_wxid": "wxid_internal",
            "content": "消息",
        }]

        messages = _messages(records, group, settings)

        self.assertEqual(messages[0].sender, "本人微信昵称")

        records[0]["sender_nickname"] = ""
        messages_without_nickname = _messages(records, group, settings)
        self.assertEqual(messages_without_nickname[0].sender, "wxid_internal")

    def test_coverage_note_reports_verified_records_and_media_limits(self) -> None:
        note = _coverage_note([
            {"msg_type": 1}, {"msg_type": 3}, {"msg_type": 47}, {"msg_type": 49},
        ], 2)
        self.assertIn("共4条、2页，0条记录无法解码", note)
        self.assertIn("图片1条", note)
        self.assertIn("表情1条", note)
        self.assertIn("应用类消息1条", note)
        self.assertIn("未做视觉或音频识别", note)

    def test_awards_use_nicknames_and_exact_quotes_from_the_requested_period(self) -> None:
        messages = [
            Message("group", datetime(2026, 11, 10, hour), sender, content)
            for hour, sender, content in (
                (9, "维护昵称", "今天先喝咖啡再开会"),
                (10, "微信原昵称", "这事听起来很有意思"),
                (11, "另一位", "饭点到了就先吃饭"),
            )
        ]
        summary = (
            "事件标题\n\n事件正文\n\n今日群聊金句：维护昵称：今天先喝咖啡再开会\n"
            "微信原昵称：这事听起来很有意思\n"
            "另一位：饭点到了就先吃饭\n\n"
            "今日群聊之星：维护昵称：积极接话，让早会更有精神。"
        )

        _validate_awards(summary, messages)

    def test_awards_reject_unmapped_or_fabricated_quote(self) -> None:
        messages = [Message("group", datetime(2026, 11, 10), "原昵称", "真实原句")]
        summary = (
            "事件标题\n\n事件正文\n\n今日群聊金句\n\n"
            "原昵称：编造句子\n原昵称：真实原句\n原昵称：真实原句\n\n"
            "今日群聊之星\n\n原昵称：理由"
        )

        with self.assertRaisesRegex(PeriodRunError, "quote_not_in_source"):
            _validate_awards(summary, messages)

    def test_enriched_awards_validate_tagged_quotes_commentary_and_titled_star(self) -> None:
        messages = [
            Message("group", datetime(2026, 12, 8, 9), "花生酱", "工作不许影响我玩和运动"),
            Message("group", datetime(2026, 12, 8, 10), "豆渣", "那我负责空手"),
            Message("group", datetime(2026, 12, 8, 11), "青云", "感觉十二月就不应该上班"),
        ]
        summary = (
            "空手套白狼公司筹备\n\n"
            "花生酱起头玩成语开公司梗，豆渣光速认领最轻省的“空手”岗位。\n"
            "毒舌锐评：业务还没影，分工已经精准避开所有体力活。\n\n"
            "今日群聊金句\n\n"
            "评选口径：优先抓打工人精神状态暴击与神补刀。\n\n"
            "【暴言暴击】花生酱：工作不许影响我玩和运动\n"
            "点评：主次关系拿捏得死死的。\n\n"
            "【神转折】豆渣：那我负责空手\n"
            "点评：用最少的字抢到最轻的活。\n\n"
            "【人间清醒】青云：感觉十二月就不应该上班\n"
            "点评：全网通过率直逼百分之百。\n\n"
            "今日群聊之星\n\n"
            "豆渣｜称号：空手创业合伙人\n"
            "评选维度：含梗量 + 节目效果\n"
            "高光战绩：在开公司接龙里火速抢占空手位，顺手贡献全天笑点。\n"
            "颁奖锐评：别人画大饼他先占好摸鱼工位，执行力令人钦佩。\n"
            "遗憾陪跑：花生酱（一句反内卷名言杀伤力极强，惜败于缺了接龙神转折）。"
        )

        _validate_awards(summary, messages)

    def test_enriched_awards_still_reject_altered_quote_and_unknown_star(self) -> None:
        messages = [
            Message("group", datetime(2026, 12, 8, 9), "花生酱", "工作不许影响我玩和运动"),
            Message("group", datetime(2026, 12, 8, 10), "豆渣", "那我负责空手"),
            Message("group", datetime(2026, 12, 8, 11), "青云", "感觉十二月就不应该上班"),
        ]
        bad_quote_summary = (
            "标题\n\n正文\n毒舌锐评：锐评。\n\n今日群聊金句\n\n"
            "评选口径：测试。\n\n"
            "【暴言暴击】花生酱：工作绝对不许影响我玩和运动\n点评：改了字。\n\n"
            "【神转折】豆渣：那我负责空手\n点评：原句。\n\n"
            "【人间清醒】青云：感觉十二月就不应该上班\n点评：原句。\n\n"
            "今日群聊之星\n\n豆渣｜称号：测试\n评选维度：含梗量\n高光战绩：有。\n颁奖锐评：好。"
        )
        with self.assertRaisesRegex(PeriodRunError, "quote_not_in_source"):
            _validate_awards(bad_quote_summary, messages)

        bad_star_summary = (
            "标题\n\n正文\n毒舌锐评：锐评。\n\n今日群聊金句\n\n"
            "评选口径：测试。\n\n"
            "【暴言暴击】花生酱：工作不许影响我玩和运动\n点评：原句。\n\n"
            "【神转折】豆渣：那我负责空手\n点评：原句。\n\n"
            "【人间清醒】青云：感觉十二月就不应该上班\n点评：原句。\n\n"
            "今日群聊之星\n\n神秘路人｜称号：测试\n评选维度：含梗量\n高光战绩：无。\n颁奖锐评：无。"
        )
        with self.assertRaisesRegex(PeriodRunError, "star_not_in_source"):
            _validate_awards(bad_star_summary, messages)

    def test_enriched_awards_preserve_special_nicknames_with_brackets_or_colons(self) -> None:
        messages = [
            Message("group", datetime(2026, 12, 8, 9), "【老板】A:B", "原句一"),
            Message("group", datetime(2026, 12, 8, 10), "乙", "原句二"),
            Message("group", datetime(2026, 12, 8, 11), "丙", "原句三"),
        ]
        summary = (
            "标题\n\n正文\n\n今日群聊金句\n\n"
            "【老板】A:B：原句一\n点评：带括号和冒号的原昵称。\n\n"
            "【神转折】乙：原句二\n点评：正常。\n\n"
            "【精准补刀】丙：原句三\n点评：正常。\n\n"
            "今日群聊之星\n\n【老板】A:B｜称号：特殊昵称测试\n"
            "评选维度：含梗量\n高光战绩：原句一。\n颁奖锐评：不崩。"
        )

        _validate_awards(summary, messages)

    def test_natural_day_stream_uses_complete_half_open_window(self) -> None:
        start = datetime(2026, 11, 4, 0, 0)
        end = datetime(2026, 11, 5, 0, 0)
        record = {
            "account_id": "account",
            "conversation_id": "room@chatroom",
            "conversation_type": "group",
            "ts": int(start.timestamp()),
            "sender": "Solkatt",
            "content": "lunch",
        }
        last_fractional_record = {**record, "ts": end.timestamp() - 0.001, "content": "late"}
        frames = [
            {"protocol": "message-stream-v1", "version": 1, "frame": "ready"},
            {"protocol": "message-stream-v1", "version": 1, "frame": "scope_begin", "scope_index": 0},
            {"protocol": "message-stream-v1", "version": 1, "frame": "record", "scope_index": 0, "record": record},
            {"protocol": "message-stream-v1", "version": 1, "frame": "record", "scope_index": 0, "record": last_fractional_record},
            {"protocol": "message-stream-v1", "version": 1, "frame": "checkpoint", "scope_index": 0, "page_index": 0},
            {"protocol": "message-stream-v1", "version": 1, "frame": "scope_end", "scope_index": 0, "record_count": 2, "page_count": 1},
            {"protocol": "message-stream-v1", "version": 1, "frame": "complete", "record_count": 2, "page_count": 1},
        ]
        completed = subprocess.CompletedProcess([], 0, "\n".join(json.dumps(frame) for frame in frames))
        with patch("wechat_minutes.period._run_source", return_value=completed) as run_source:
            records, pages = _read_stream(
                Path("python"), Path("source"), Path("data"), "group",
                "account", "room@chatroom", start, end,
            )

        request = json.loads(run_source.call_args.kwargs["stdin"])
        self.assertEqual(request["since_ts"], math.nextafter(start.timestamp(), -math.inf))
        self.assertEqual(request["until_ts"], math.nextafter(end.timestamp(), -math.inf))
        self.assertEqual(records, [record, last_fractional_record])
        self.assertEqual(pages, 1)

    def test_stream_without_final_complete_frame_is_rejected(self) -> None:
        frames = [
            {"protocol": "message-stream-v1", "version": 1, "frame": "ready"},
            {"protocol": "message-stream-v1", "version": 1, "frame": "scope_begin", "scope_index": 0},
        ]
        completed = subprocess.CompletedProcess([], 0, "\n".join(json.dumps(frame) for frame in frames))
        with patch("wechat_minutes.period._run_source", return_value=completed):
            with self.assertRaisesRegex(PeriodRunError, "stream_not_complete"):
                _read_stream(
                    Path("python"), Path("source"), Path("data"), "group",
                    "account", "room@chatroom",
                    datetime(2026, 11, 4), datetime(2026, 11, 5),
                )

    def test_stream_rejects_records_outside_scope_brackets(self) -> None:
        record = {
            "account_id": "account",
            "conversation_id": "room@chatroom",
            "conversation_type": "group",
            "ts": 1793750400,
            "sender": "sender",
            "content": "message",
        }
        frames = [
            {"protocol": "message-stream-v1", "version": 1, "frame": "ready"},
            {"protocol": "message-stream-v1", "version": 1, "frame": "record", "scope_index": 0, "record": record},
            {"protocol": "message-stream-v1", "version": 1, "frame": "scope_begin", "scope_index": 0},
            {"protocol": "message-stream-v1", "version": 1, "frame": "scope_end", "scope_index": 0, "record_count": 1, "page_count": 0},
            {"protocol": "message-stream-v1", "version": 1, "frame": "complete", "record_count": 1, "page_count": 0},
        ]
        completed = subprocess.CompletedProcess([], 0, "\n".join(json.dumps(frame) for frame in frames))
        with patch("wechat_minutes.period._run_source", return_value=completed):
            with self.assertRaisesRegex(PeriodRunError, "stream_frame_order_invalid"):
                _read_stream(
                    Path("python"), Path("source"), Path("data"), "group",
                    "account", "room@chatroom",
                    datetime(2026, 11, 4), datetime(2026, 11, 5),
                )

    def test_target_lookup_rechecks_exact_label_without_persisting_scope(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_root = root / "accounts"
            data_root.mkdir()
            (data_root / "other").mkdir()
            (data_root / "target").mkdir()
            scope_path = root / "private" / "scope.json"

            def source_call(_python, _source, arguments, **_kwargs):
                if arguments[-1] == "other":
                    return subprocess.CompletedProcess(arguments, 1, "")
                payload = {
                    "available": True,
                    "conversations": [{
                        "account_id": "target",
                        "conversation_id": "room@chatroom",
                        "conversation_type": "group",
                        "label": "昵称：Example Group",
                    }],
                }
                return subprocess.CompletedProcess(arguments, 0, json.dumps(payload))

            with patch("wechat_minutes.period._run_source", side_effect=source_call):
                scope = _find_target(Path("python"), Path("source"), data_root, "Example Group")

            self.assertEqual(scope, ("target", "room@chatroom", "Example Group"))
            self.assertFalse(scope_path.exists())

    def test_target_lookup_ignores_emoji_and_punctuation_only_when_unique(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_root = root / "accounts"
            data_root.mkdir()
            (data_root / "target").mkdir()
            payload = {
                "available": True,
                "conversations": [{
                    "account_id": "target",
                    "conversation_id": "room@chatroom",
                    "conversation_type": "group",
                    "label": "昵称：Example Group 🦶🏻！",
                }],
            }
            completed = subprocess.CompletedProcess([], 0, json.dumps(payload, ensure_ascii=False))
            with patch("wechat_minutes.period._run_source", return_value=completed):
                scope = _find_target(
                    Path("python"), Path("source"), data_root, "Example Group",
                )

        self.assertEqual(scope, ("target", "room@chatroom", "Example Group 🦶🏻！"))

    def test_target_lookup_rejects_ambiguous_emoji_insensitive_names(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            data_root = Path(folder) / "accounts"
            data_root.mkdir()
            (data_root / "target").mkdir()
            payload = {
                "available": True,
                "conversations": [
                    {
                        "account_id": "target",
                        "conversation_id": "one@chatroom",
                        "conversation_type": "group",
                        "label": "昵称：Example Group 🦶🏻！",
                    },
                    {
                        "account_id": "target",
                        "conversation_id": "two@chatroom",
                        "conversation_type": "group",
                        "label": "昵称：Example Group😈",
                    },
                ],
            }
            completed = subprocess.CompletedProcess([], 0, json.dumps(payload, ensure_ascii=False))
            with patch("wechat_minutes.period._run_source", return_value=completed):
                with self.assertRaisesRegex(PeriodRunError, "target_group_not_unique"):
                    _find_target(
                        Path("python"), Path("source"), data_root,
                        "Example Group",
                    )


if __name__ == "__main__":
    unittest.main()
