# -*- coding: utf-8 -*-
"""离线回归测试：按真实时长的音视频上报与任务点识别."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CX_DATA_HOME", tempfile.mkdtemp(prefix="cx-video-time-"))

from api import base as base_mod  # noqa: E402
from api.base import Chaoxing, StudyResult  # noqa: E402
from api.decode import (  # noqa: E402
    _process_video_task,
    decode_course_point,
)


def _chapter_html(point_id, title, job_count=None, unfinished=None, done=False):
    parts = [
        '<div class="chapter_unit"><ul><li><div class="chapter_item" id="cur%s">' % point_id,
        '<a class="clicktitle">%s</a>' % title,
        '<div class="catalog_task">',
    ]
    if job_count is not None:
        parts.append('<input type="hidden" class="knowledgeJobCount" value="%s"/>' % job_count)
    if done:
        parts.append('<span class="bntHoverTips">已完成</span>')
    if unfinished is not None:
        parts.append('<span class="catalog_points_yi">%s</span>' % unfinished)
    parts.append('</div></div></li></ul></div>')
    return ''.join(parts)


class UnfinishedCountDecodeTestCase(unittest.TestCase):
    """辅导材料(非任务点)的 catalog_points_yi=0，不能再被当成待刷任务."""

    def test_zero_unfinished_without_job_count_is_finished(self):
        html = _chapter_html("1", "1.1.1 辅导材料", unfinished="0")
        point = decode_course_point(html)["points"][0]
        self.assertEqual(point["unfinished_count"], 0)
        self.assertTrue(point["has_finished"])

    def test_real_task_point_with_one_left_is_still_pending(self):
        html = _chapter_html("2", "1.2.2 音频视频", job_count="1", unfinished="1")
        point = decode_course_point(html)["points"][0]
        self.assertEqual(point["unfinished_count"], 1)
        self.assertFalse(point["has_finished"])
        self.assertEqual(point["jobCount"], "1")

    def test_hover_finished_stays_finished(self):
        html = _chapter_html("3", "1.6 本章思考与练习", done=True)
        self.assertTrue(decode_course_point(html)["points"][0]["has_finished"])


class AudioJobDecodeTestCase(unittest.TestCase):
    """音频必须按 insertaudio / .mp3 识别，走 Audio 的 dtype 和 Referer."""

    def _card(self, name, module, kind):
        return {
            "type": "video",
            "jobid": "j1",
            "otherInfo": "nodeId_1-cpi_2",
            "mid": "m1",
            "objectId": "o1",
            "aid": "a1",
            "property": {"name": name, "module": module, "type": kind},
        }

    def test_mp3_is_audio(self):
        job = _process_video_task(self._card("a.mp3", "insertaudio", ".mp3"))
        self.assertTrue(job["is_audio"])

    def test_mp4_is_not_audio(self):
        job = _process_video_task(self._card("a.mp4", "insertvideo", ".mp4"))
        self.assertFalse(job["is_audio"])

    def test_extension_alone_is_enough(self):
        job = _process_video_task(self._card("a.MP3", "", ""))
        self.assertTrue(job["is_audio"])


class ForceVideoTimeTestCase(unittest.TestCase):
    """force_video_time: 禁用秒过、按 reportTimeInterval 上报、续播不回卷."""

    def _run(self, verdict, job=None, job_info=None, speed=1.0):
        cx = Chaoxing(force_video_time=True)
        clock = {"now": 1000.0}
        calls = []

        def fake_time():
            return clock["now"]

        def fake_sleep(seconds):
            clock["now"] += seconds

        def fake_log(session, course, job_, info, dtoken, duration, playing,
                     _type="Video", **kwargs):
            calls.append((clock["now"], playing, kwargs.get("_isdrag")))
            return verdict(playing, kwargs.get("_isdrag"))

        job = job or {"name": "测试视频", "playTime": 0, "jobid": "j1",
                      "objectid": "o1", "otherinfo": "nodeId_1", "rt": "1",
                      "videoFaceCaptureEnc": "", "attDuration": "", "attDurationEnc": ""}
        with mock.patch.object(base_mod.SessionManager, "get_session", return_value=object()), \
                mock.patch.object(cx, "_video_metadata", return_value=("dtoken", 100)), \
                mock.patch.object(cx, "video_progress_log", side_effect=fake_log), \
                mock.patch.object(cx, "_refresh_video_bar", return_value=None), \
                mock.patch.object(base_mod.time, "time", fake_time), \
                mock.patch.object(base_mod.time, "sleep", fake_sleep):
            result = cx._study_video({}, job, job_info or {"reportTimeInterval": 60}, speed)
        return result, calls

    def test_no_instant_pass_and_waits_report_interval(self):
        result, calls = self._run(lambda playing, isdrag: (playing >= 100, 200))
        self.assertEqual(result, StudyResult.SUCCESS)
        # 第一次不是“瞬间完成”，是从 0 秒开始；进度到 100 才用 isdrag=4 收尾。
        self.assertEqual(calls[0][1:], (0, 0))
        self.assertEqual(calls[-1][1:], (100, 4))
        gaps = [round(b[0] - a[0]) for a, b in zip(calls, calls[1:])]
        self.assertTrue(gaps)
        self.assertTrue(all(gap >= 60 for gap in gaps), gaps)

    def test_report_time_interval_is_not_clamped_to_30(self):
        result, calls = self._run(
            lambda playing, isdrag: (playing >= 100, 200),
            job_info={"reportTimeInterval": 10},
        )
        self.assertEqual(result, StudyResult.SUCCESS)
        gaps = [round(b[0] - a[0]) for a, b in zip(calls, calls[1:])]
        self.assertTrue(gaps)
        self.assertTrue(all(gap >= 10 for gap in gaps), gaps)
        self.assertTrue(any(gap == 10 for gap in gaps), gaps)

    def test_configured_speed_is_ignored(self):
        result, calls = self._run(
            lambda playing, isdrag: (playing >= 100, 200), speed=2.0)
        self.assertEqual(result, StudyResult.SUCCESS)
        # 强制模式按真实时间 1:1 推进：100 秒的片子在 120 秒后到片尾，而不是 60 秒。
        self.assertGreaterEqual(calls[-1][0] - calls[0][0], 100)

    def test_resume_does_not_rewind(self):
        job = {"name": "测试视频", "playTime": 60000, "jobid": "j1",
               "objectid": "o1", "otherinfo": "nodeId_1", "rt": "1",
               "videoFaceCaptureEnc": "", "attDuration": "", "attDurationEnc": ""}
        result, calls = self._run(lambda playing, isdrag: (playing >= 100, 200), job=job)
        self.assertEqual(result, StudyResult.SUCCESS)
        self.assertEqual(calls[0][1], 60)

    def test_audio_type_uses_audio_headers(self):
        cx = Chaoxing(force_video_time=True)
        seen = {}

        def fake_meta(session, job, headers):
            seen["headers"] = headers
            return ("dtoken", 10)

        job = {"name": "测试音频", "playTime": 0, "jobid": "j1",
               "objectid": "o1", "otherinfo": "nodeId_1", "rt": "1"}
        with mock.patch.object(base_mod.SessionManager, "get_session", return_value=object()), \
                mock.patch.object(cx, "_video_metadata", side_effect=fake_meta), \
                mock.patch.object(cx, "video_progress_log", return_value=(True, 200)), \
                mock.patch.object(cx, "_refresh_video_bar", return_value=None), \
                mock.patch.object(base_mod.time, "time", return_value=1000.0), \
                mock.patch.object(base_mod.time, "sleep", return_value=None):
            result = cx._study_video({}, job, {"reportTimeInterval": 60}, 1.0, _type="Audio")
        self.assertEqual(result, StudyResult.SUCCESS)
        self.assertIs(seen["headers"], base_mod.gc.AUDIO_HEADERS)

    def test_full_duration_unpassed_item_is_eventually_error(self):
        result, calls = self._run(lambda playing, isdrag: (False, 200))
        self.assertEqual(result, StudyResult.ERROR)
        # 到达片尾后仍在按节奏重报，未确认就以失败收场，不能当成功。
        full_calls = [c for c in calls if c[2] == 4]
        self.assertTrue(full_calls)
        self.assertGreater(len(full_calls), 1)
        self.assertTrue(all(c[2] == 4 for c in full_calls))


if __name__ == "__main__":
    unittest.main()
