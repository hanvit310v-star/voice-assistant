# -*- coding: utf-8 -*-
"""
말이 시작됐는지 / 끝났는지 판단하는 부품 (VAD = 음성 구간 감지).

마이크에서 20ms마다 들어오는 '소리 크기(RMS)'만 보고 판단합니다. (하드웨어·네트워크 없는 순수 계산 → 테스트 쉬움)
  - 처음 0.25초로 '주변 소음 크기'를 재고, 그보다 확실히 큰 소리가 이어지면 '말 시작'
  - 말이 시작된 뒤 조용한 시간이 end_silence 초 이어지면 '말 끝' (갤럭시 제미나이처럼 말 끝나면 자동 실행)
  - 말이 시작되지 않은 채 no_speech_timeout 초가 지나면 '말 없음', max_seconds를 넘으면 '너무 김'

[직접 고칠 수 있는 곳] settings.json 의 end_silence_seconds(말 끝 판단 시간), no_speech_timeout_seconds,
  vad_min_level(너무 작은 소리는 말로 치지 않는 기준. 마이크가 작으면 낮추고, 잡음 때문에 안 끝나면 높이세요)
"""
import math

import numpy as np


class EndpointDetector:
    BLOCK = 0.02            # 한 번에 들어오는 소리 길이(초)
    CALIBRATE = 0.25        # 처음 이 시간 동안 주변 소음을 잼
    START_BLOCKS = 6        # 이만큼(0.12초) 연속으로 크면 '말 시작'
    MAX_FLOOR = 1200.0      # 주변 소음이 이보다 크게 측정돼도 이 값으로 제한 (처음부터 말한 경우 대비)

    def __init__(self, end_silence=1.0, no_speech_timeout=7.0, max_seconds=30.0, min_level=30.0):
        self.end_silence = end_silence
        self.no_speech_timeout = no_speech_timeout
        self.max_seconds = max_seconds
        self.min_level = float(min_level)
        self.t = 0.0                  # 지금까지 들어온 시간
        self.floor = None             # 주변 소음 크기
        self._cal = []                # 소음 측정용 값
        self.speaking = False
        self.speech_started_at = None
        self.last_voice_at = 0.0      # 마지막으로 '큰 소리'였던 시각
        self._loud_run = 0
        self.speech_time = 0.0        # 말한 시간 합계

    # --- 기준값 -----------------------------------------------------------
    def start_threshold(self):
        return max(self.min_level, (self.floor or 0.0) * 3.5)

    def keep_threshold(self):
        """말하는 중에는 조금 낮은 기준(말 사이 작은 소리도 '말'로 인정)."""
        return max(self.min_level * 0.6, (self.floor or 0.0) * 2.2)

    # --- 한 조각 처리 -------------------------------------------------------
    def feed(self, rms, dt=None):
        """rms: 이번 조각의 소리 크기(int16 기준 0~32768). 돌려주는 값: None | 'speech_start' | 'end' | 'no_speech' | 'max'"""
        dt = self.BLOCK if dt is None else dt
        self.t += dt
        if self.floor is None:
            self._cal.append(rms)
            if self.t >= self.CALIBRATE:
                self.floor = min(sorted(self._cal)[len(self._cal) // 4], self.MAX_FLOOR)  # 아래쪽 25% 지점 = 조용할 때 크기
            # 측정 중에도 아주 큰 소리면 말 시작 판단은 허용
        if self.t >= self.max_seconds:
            return "max"

        thr = self.start_threshold() if not self.speaking else self.keep_threshold()
        loud = rms > thr
        if not self.speaking:
            if self.floor is not None and not loud:
                # 말 시작 전에는 주변 소음 기준을 천천히 갱신 (에어컨 소리 등이 바뀌어도 따라감)
                self.floor = min(self.MAX_FLOOR, self.floor * 0.98 + rms * 0.02)
            self._loud_run = self._loud_run + 1 if loud else 0
            if self._loud_run >= self.START_BLOCKS and self.floor is not None:
                self.speaking = True
                self.speech_started_at = self.t - self._loud_run * dt
                self.last_voice_at = self.t
                self.speech_time = self._loud_run * dt
                return "speech_start"
            if self.t >= self.no_speech_timeout:
                return "no_speech"
            return None

        if loud:
            self.last_voice_at = self.t
            self.speech_time += dt
        elif self.t - self.last_voice_at >= self.end_silence and self.speech_time >= 0.25:
            return "end"
        return None

    def silence_after_voice(self):
        """마지막 큰 소리 이후 흐른 시간(트리밍용)."""
        return max(0.0, self.t - self.last_voice_at)


def rms_to_level(rms, quiet=60.0, loud=5000.0):
    """소리 크기를 0~1(화면 파형 높이)로. 사람 귀처럼 로그 눈금을 씀."""
    if rms <= quiet:
        return 0.0
    v = (math.log10(rms) - math.log10(quiet)) / (math.log10(loud) - math.log10(quiet))
    return max(0.0, min(1.0, v))


class LevelMeter:
    """화면 파형 높이용 '자동 눈금'. 멀리서 작게 말해도 막대가 움직이도록, 최근 가장 컸던 소리를 기준(꽉 찬 높이)으로 삼는다."""

    def __init__(self, min_ref=150.0):
        self.ref = min_ref
        self.min_ref = min_ref

    def update(self, rms, floor=None):
        self.ref = max(self.min_ref, self.ref * 0.9993, rms)          # 기준은 천천히(약 30초) 줄어듦
        quiet = max(4.0, (floor or 5.0) * 1.5)                          # 주변 소음 위로 올라와야 움직임
        return rms_to_level(rms, quiet=quiet, loud=max(self.ref, quiet * 4))


def normalize_pcm(raw, target_peak=22000.0, max_gain=60.0):
    """음성 인식 서버로 보내기 전에 '소리 키우기'(자동 볼륨 조절). (새 소리 bytes, 적용한 배율) 반환.
    - 마이크에서 멀리 떨어져 말하면 소리가 너무 작아 인식이 틀리므로, 말소리 크기를 일정하게 맞춰 줌
    - 말한 구간이 뚜렷하지 않으면(소음뿐이면) 키우지 않음 (소음을 키우면 오히려 틀림)
    - 가장 큰 소리가 target_peak 정도가 되게 키우고(max_gain배까지), 넘치는 부분은 잘라냄"""
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if a.size < 3200:
        return raw, 1.0
    a = a - a.mean()                                         # 직류 성분 제거
    n = a.size // 320 * 320
    rms = np.sqrt((a[:n].reshape(-1, 320) ** 2).mean(axis=1))
    noise = float(np.percentile(rms, 20))
    speech = rms[rms > max(noise * 3.0, 8.0)]
    if speech.size < 3:
        return raw, 1.0
    peak = float(np.percentile(np.abs(a), 99.7))
    gain_peak = target_peak / max(peak, 1.0)
    gain_rms = 4500.0 / max(float(np.percentile(speech, 90)), 1.0)   # 말소리 평균이 너무 커지지 않게
    gain = max(1.0, min(max_gain, gain_peak, gain_rms))
    if gain < 1.05:
        return raw, 1.0
    out = np.clip(a * gain, -32768, 32767).astype(np.int16)
    return out.tobytes(), gain
