#!/usr/bin/env python3
"""Hardware-free checks that paired-regression scoring rejects incorrect edge selections."""

from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import regression_test as regression
import tstest


def source_edges(pulses=4000):
    return [
        (cycle * regression.PERIOD_NS + offset, polarity)
        for cycle in range(pulses)
        for offset, polarity in ((0, "+"), (regression.PULSE_WIDTH_NS, "-"))
    ]


def selected_edges(divider, phase=0):
    return source_edges()[divider - 1 + phase :: divider]


def polarity_batches(records):
    """The wire may emit one polarity before the other inside each 100 ms flush window."""
    return sorted(records, key=lambda rec: (rec[0] // 100_000_000, rec[1] != "+", rec[0]))


def old_batch_divider(divider):
    """Original failure: count all available rising captures before the falling captures."""
    return polarity_batches(source_edges())[divider - 1 :: divider]


class BothDividerTests(unittest.TestCase):
    def score(self, records, divider):
        ph = tstest.Phase()
        with redirect_stdout(io.StringIO()):
            regression._expect_both_divider(
                ph, records, divider, regression.PERIOD_NS, regression.PULSE_WIDTH_NS
            )
        return ph.ok

    def test_correct_selection_accepts_batched_wire_and_either_starting_edge(self):
        for divider in (2, 3, 5):
            for start in (0, 1):
                with self.subTest(divider=divider, starting_edge=start):
                    self.assertTrue(
                        self.score(polarity_batches(selected_edges(divider, start)), divider)
                    )

    def test_original_batch_order_selection_is_rejected(self):
        for divider in (2, 3, 5):
            with self.subTest(divider=divider):
                records = old_batch_divider(divider)
                self.assertEqual(len(records), len(selected_edges(divider)))
                self.assertFalse(self.score(records, divider))

    def test_missing_duplicate_timing_and_polarity_defects_are_rejected(self):
        for divider in (2, 3, 5):
            clean = selected_edges(divider)
            middle = len(clean) // 2
            missing = clean[:middle] + clean[middle + 1 :]
            duplicate = clean[:middle] + [clean[middle]] + clean[middle:]
            timing = list(clean)
            timing[middle] = (timing[middle][0] + 16, timing[middle][1])
            polarity = list(clean)
            stamp, pol = polarity[middle]
            polarity[middle] = (stamp, "-" if pol == "+" else "+")
            for name, records in (
                ("missing", missing),
                ("duplicate", duplicate),
                ("timing", timing),
                ("polarity", polarity),
            ):
                with self.subTest(divider=divider, defect=name):
                    self.assertFalse(self.score(polarity_batches(records), divider))

    def test_backwards_substream_is_not_hidden_by_host_sorting(self):
        for divider in (2, 3, 5):
            records = selected_edges(divider)
            middle = len(records) // 2
            other = middle + (1 if divider % 2 == 0 else 2)
            records[middle], records[other] = records[other], records[middle]
            with self.subTest(divider=divider):
                self.assertFalse(self.score(records, divider))

    def test_capture_quantization_is_accepted(self):
        for divider in (2, 3, 5):
            records = [
                (stamp + (4 if i % 2 else -4), polarity)
                for i, (stamp, polarity) in enumerate(selected_edges(divider))
            ]
            with self.subTest(divider=divider):
                self.assertTrue(self.score(polarity_batches(records), divider))

    def test_empty_and_short_traces_fail(self):
        for records in ([], selected_edges(3)[:3]):
            self.assertFalse(self.score(records, 3))

    def test_registered_for_every_channel_and_wire(self):
        phases = [pd for pd in regression.PHASES if pd.fn is regression.phase_both_divider]
        self.assertEqual([pd.params["divider"] for pd in phases], [2, 3, 5])
        self.assertTrue(all(pd.per_channel and pd.wires == regression.WIRES for pd in phases))

    def test_phase_rejects_loss_wrong_channel_and_missing_load(self):
        for defect in (None, "loss", "other channel", "empty"):
            cap = tstest.Capture("binary", chans={1: polarity_batches(selected_edges(3))})
            if defect == "loss":
                cap.loss[1] = [0, 1]
            elif defect == "other channel":
                cap.chans[2] = [cap.chans[1][0]]
            elif defect == "empty":
                cap.chans.clear()
            ctx = SimpleNamespace(
                ph=tstest.Phase(), src=Mock(), tic=Mock(), channel=1, wire="binary", duration=2.0
            )
            with self.subTest(defect=defect), patch.object(
                tstest, "capture", return_value=cap
            ), redirect_stdout(io.StringIO()):
                regression.phase_both_divider(ctx, 3)
            self.assertEqual(ctx.ph.ok, defect is None)


class SerialControlTests(unittest.TestCase):
    def test_resets_keep_client_and_live_stream_synchronized(self):
        for initial_stream in (False, True):
            with self.subTest(initial_stream=initial_stream):
                state = SimpleNamespace(
                    stream_on=initial_stream, serial_on=False, baud=115200, error='0,"No error"'
                )
                tic = regression.tsctl.LectroTIC4.__new__(regression.tsctl.LectroTIC4)
                tic._stream_on = initial_stream
                tic._ser = Mock(timeout=0.5)

                def write(data):
                    command = data.decode().strip()
                    # Like the device, a successful non-query command clears the error latch.
                    if not command.endswith("?") and not command.startswith("SER:BAUD "):
                        state.error = '0,"No error"'
                    if command == "*RST":
                        state.stream_on, state.serial_on, state.baud = True, False, 115200
                    elif command.startswith("OUTP:STAT "):
                        state.stream_on = command.endswith("ON")
                    elif command.startswith("SER:STAT "):
                        state.serial_on = command.endswith("ON")
                    elif command.startswith("SER:BAUD "):
                        baud = int(command.split()[1])
                        if baud < 100:
                            state.error = '-222,"Data out of range"'
                        else:
                            state.baud = baud
                            state.error = '0,"No error"'
                    elif command == "*CLS":
                        pass  # cleared above, like every successful command
                    elif command.endswith("?"):
                        replies = {
                            "SER:STAT?": str(int(state.serial_on)),
                            "SER:BAUD?": str(state.baud),
                            "SYST:ERR?": state.error,
                            "*IDN?": "Lectrobox,LectroTIC-4,test,version",
                        }
                        tic._ser.readline.return_value = (replies[command] + "\n").encode()
                    else:
                        self.assertEqual(command, "FORM:DATA TEXT")
                    return len(data)

                def drain(ser):
                    self.assertIs(ser, tic._ser)
                    # A live source never becomes quiet unless query pauses the device.
                    if state.stream_on:
                        raise TimeoutError("Timestamp stream did not become quiet")

                tic._ser.write.side_effect = write
                tic.discard_pending = Mock(side_effect=lambda: drain(tic._ser))
                tic.reset = Mock(wraps=tic.reset)
                ctx = SimpleNamespace(tic=tic, ph=tstest.Phase())
                with patch.object(regression.tsctl, "_drain_raw", side_effect=drain), patch.object(
                    regression.time, "sleep"
                ), redirect_stdout(io.StringIO()):
                    regression.phase_serial_ctl(ctx)

                self.assertTrue(ctx.ph.ok)
                self.assertEqual(tic.reset.call_count, 2)
                self.assertTrue(tic.get_stream_enabled())
                self.assertTrue(state.stream_on)
                self.assertEqual((state.serial_on, state.baud), (False, 115200))


class QueryBacklogTests(unittest.TestCase):
    def test_backlog_phase_checks_replies_load_and_stream_state(self):
        for wire in regression.WIRES:
            for defect in (None, "reply", "no backlog", "no resume", "not silent"):
                with self.subTest(wire=wire, defect=defect):
                    tic = Mock()
                    tic._ser.in_waiting = 0 if defect == "no backlog" else 4096
                    tic.idn.return_value = "Lectrobox,LectroTIC-4,test,version"
                    tic._stream_on = False
                    tic.set_stream_enabled.side_effect = lambda on: setattr(tic, "_stream_on", on)
                    responses = {
                        "*IDN?": tic.idn.return_value,
                        "FORM:DATA?": "TEXT" if wire == "text" else "BIN",
                        "INP1:DIV?": "1",
                        "OUTP:STAT?": "0",
                    }
                    tic.query.side_effect = lambda command: (
                        "timestamp fragment" if defect == "reply" else responses[command]
                    )
                    tic.read_raw.side_effect = lambda duration: (
                        b"stream data"
                        if (tic._stream_on and defect != "no resume") or defect == "not silent"
                        else b""
                    )
                    ctx = SimpleNamespace(
                        tic=tic, src=Mock(), ph=tstest.Phase(), channel=1, wire=wire
                    )
                    with patch.object(regression.time, "sleep"), redirect_stdout(io.StringIO()):
                        regression.phase_query_backlog(ctx)
                    self.assertEqual(ctx.ph.ok, defect is None)
                    self.assertEqual(tic.query.call_count, 9)
                    self.assertEqual(tic.discard_pending.call_count, 2)
                    calls = [call[0] for call in tic.method_calls]
                    first, last = calls.index("query"), len(calls) - 1 - calls[::-1].index("query")
                    self.assertNotIn("discard_pending", calls[first : last + 1])
                    self.assertFalse(tic._stream_on)
                    self.assertEqual(ctx.src.off.call_count, 2)

    def test_backlog_phase_registered_for_each_channel_and_wire(self):
        phases = [pd for pd in regression.PHASES if pd.fn is regression.phase_query_backlog]
        self.assertEqual(len(phases), 1)
        self.assertTrue(phases[0].per_channel)
        self.assertEqual(phases[0].wires, regression.WIRES)


def finite_both_capture(pulses, divider, progress=0, channel=1, wire="binary"):
    records = []
    for cycle in range(pulses):
        for offset, polarity in ((0, "+"), (regression.FINITE_WIDTH_NS, "-")):
            progress += 1
            if progress == divider:
                progress = 0
                records.append(
                    (10 * tstest.NS + cycle * regression.FINITE_SPACING_NS + offset, polarity)
                )
    return tstest.Capture(wire, chans={channel: records})


class FiniteBothDividerTests(unittest.TestCase):
    def score(self, cap, pulses, divider, progress=0):
        ph = tstest.Phase()
        with redirect_stdout(io.StringIO()):
            regression._expect_finite_both_divider(ph, cap, 1, pulses, divider, progress)
        return ph.ok

    def test_correct_finite_selection_and_carry_accept_batched_wire(self):
        for divider in (3, 5):
            for pulses, carry in ((1031, 0), (2, 2062 % divider)):
                cap = finite_both_capture(pulses, divider, carry)
                cap.chans[1] = polarity_batches(cap.chans[1])
                with self.subTest(divider=divider, pulses=pulses, carry=carry):
                    self.assertTrue(self.score(cap, pulses, divider, carry))

    def test_no_missing_duplicate_or_shifted_finite_edge_is_trimmed(self):
        for divider in (3, 5):
            for index in (0, 100, -1):
                for defect in ("missing", "duplicate", "polarity", "timing"):
                    cap = finite_both_capture(1031, divider)
                    stamp, pol = cap.chans[1][index]
                    if defect == "missing":
                        del cap.chans[1][index]
                    elif defect == "duplicate":
                        cap.chans[1].insert(index, (stamp, pol))
                    elif defect == "polarity":
                        cap.chans[1][index] = (stamp, "-" if pol == "+" else "+")
                    else:
                        cap.chans[1][index] = (stamp + 16, pol)
                    with self.subTest(divider=divider, index=index, defect=defect):
                        self.assertFalse(self.score(cap, 1031, divider))

    def test_first_frame_batch_order_and_lost_continuation_carry_fail(self):
        for divider in (3, 5):
            raw = finite_both_capture(1031, 1).chans[1]
            selected_in_batch_order = polarity_batches(raw)[divider - 1 :: divider]
            cap = tstest.Capture("binary", chans={1: selected_in_batch_order})
            with self.subTest(divider=divider, defect="batch order"):
                self.assertFalse(self.score(cap, 1031, divider))
            with self.subTest(divider=divider, defect="lost carry"):
                self.assertFalse(
                    self.score(finite_both_capture(2, divider), 2, divider, 2062 % divider)
                )

    def test_loss_wrong_channel_and_backwards_substream_fail(self):
        for defect in ("overcapture", "overflow", "other channel", "backwards"):
            cap = finite_both_capture(1031, 3)
            if defect == "other channel":
                cap.chans[2] = [cap.chans[1][0]]
            elif defect == "backwards":
                cap.chans[1][100], cap.chans[1][102] = cap.chans[1][102], cap.chans[1][100]
            else:
                cap.loss[1] = [int(defect == "overcapture"), int(defect == "overflow")]
            with self.subTest(defect=defect):
                self.assertFalse(self.score(cap, 1031, 3))

    def test_capture_quantization_is_accepted(self):
        cap = finite_both_capture(1031, 3)
        cap.chans[1] = [
            (stamp + (4 if i % 2 else -4), pol) for i, (stamp, pol) in enumerate(cap.chans[1])
        ]
        self.assertTrue(self.score(cap, 1031, 3))

    def test_finite_phase_has_one_initial_clear_and_no_carry_reset(self):
        for divider in (3, 5):
            for wire in regression.WIRES:
                ctx = SimpleNamespace(
                    ph=tstest.Phase(), src=Mock(), tic=Mock(), channel=1, wire=wire
                )
                timeline = Mock()
                timeline.attach_mock(ctx.src, "src")
                timeline.attach_mock(ctx.tic, "tic")
                ctx.src.burst.return_value = regression.FINITE_SPACING_NS
                captures = [
                    finite_both_capture(1031, divider, wire=wire),
                    finite_both_capture(2, divider, 2062 % divider, wire=wire),
                ]
                with patch.object(tstest, "capture", side_effect=captures) as capture, patch.object(
                    regression.time, "sleep"
                ), redirect_stdout(io.StringIO()):
                    timeline.attach_mock(capture, "capture")
                    regression.phase_both_divider_burst(ctx, divider)
                self.assertTrue(ctx.ph.ok)
                calls = timeline.mock_calls
                bursts = [i for i, c in enumerate(calls) if c[0] == "src.burst"]
                self.assertEqual([calls[i].args[2] for i in bursts], [1031, 2])
                self.assertEqual(ctx.tic.discard_pending.call_count, 1)
                for i, call in enumerate(calls):
                    if call[0] in (
                        "tic.discard_pending",
                        "tic.send",
                        "tic.set_divider",
                        "tic.set_slope",
                    ):
                        self.assertLess(i, bursts[0], "input or carry was cleared between frames")
                    if call[0] == "capture":
                        self.assertIs(call.args[0], ctx.tic)
                        self.assertEqual(call.args[1], wire)
                        self.assertEqual(call.kwargs, {"discard": False})
                for burst in bursts:
                    end = next(i for i in range(burst + 1, len(calls)) if calls[i][0] == "capture")
                    self.assertTrue(
                        any(
                            c[0] == "src.pg.set_state" and c.args == (1, False)
                            for c in calls[burst:end]
                        )
                    )

    def test_new_phases_are_per_channel_and_per_wire(self):
        phases = [
            pd
            for pd in regression.PHASES
            if pd.fn in (regression.phase_both_divider_burst, regression.phase_both_divider_sparse)
        ]
        self.assertEqual(len(phases), 3)
        self.assertTrue(all(pd.per_channel and pd.wires == regression.WIRES for pd in phases))


class SparseBothDividerTests(unittest.TestCase):
    def run_phase(self, wire, defect=None):
        ctx = SimpleNamespace(ph=tstest.Phase(), src=Mock(), tic=Mock(), channel=1, wire=wire)
        ctx.src.burst.return_value = regression.FINITE_SPACING_NS
        timeline = Mock()
        timeline.attach_mock(ctx.src, "src")
        timeline.attach_mock(ctx.tic, "tic")
        now = 0.0
        captured = 0

        def sleep(delay):
            nonlocal now
            now += delay

        def check(context):
            if context == "starting sparse BOTH pulse" and defect == "late enable":
                sleep(0.2)

        def capture(tic, got_wire, duration, discard=True):
            nonlocal captured
            self.assertIs(tic, ctx.tic)
            self.assertEqual(got_wire, wire)
            self.assertFalse(discard, "sparse reads must preserve divider carry")
            sleep(duration)
            if captured == 0:
                records = [(20 * tstest.NS, "+")]
                if defect == "held rise":
                    records = []
                elif defect == "extra pulse":
                    records *= 2
                elif defect == "wrong polarity":
                    records = [(20 * tstest.NS, "-")]
                elif defect == "late read":
                    sleep(0.2)
            elif captured == 1:
                records = [(20 * tstest.NS, "+")] if defect == "held rise" else []
            else:
                records = [] if defect == "lost fall carry" else [(22 * tstest.NS, "-")]
            captured += 1
            cap = tstest.Capture(wire, chans={1: records})
            if defect == "loss":
                cap.loss[1] = [0, 1]
            elif defect == "other channel":
                cap.chans[2] = [(20 * tstest.NS, "+")]
            return cap

        ctx.src._check.side_effect = check
        with patch.object(regression.time, "sleep", side_effect=sleep), patch.object(
            regression.time, "monotonic", side_effect=lambda: now
        ), patch.object(tstest, "capture", side_effect=capture) as mocked_capture, redirect_stdout(
            io.StringIO()
        ):
            timeline.attach_mock(mocked_capture, "capture")
            regression.phase_both_divider_sparse(ctx)
        return ctx, timeline.mock_calls

    def test_sparse_tail_is_delivered_without_waiting_for_fall(self):
        for wire in regression.WIRES:
            with self.subTest(wire=wire):
                ctx, _ = self.run_phase(wire)
                self.assertTrue(ctx.ph.ok)

    def test_held_tail_wrong_carry_timing_loss_and_extra_edges_fail(self):
        for wire in regression.WIRES:
            for defect in (
                "held rise",
                "extra pulse",
                "wrong polarity",
                "lost fall carry",
                "late read",
                "late enable",
                "loss",
                "other channel",
            ):
                with self.subTest(wire=wire, defect=defect):
                    ctx, _ = self.run_phase(wire, defect)
                    self.assertFalse(ctx.ph.ok)
                    self.assertEqual(ctx.src.pg.set_state.call_args.args, (1, False))

    def test_sparse_staging_and_reads_cannot_clear_the_primed_carry(self):
        ctx, calls = self.run_phase("binary")
        bursts = [i for i, c in enumerate(calls) if c[0] == "src.burst"]
        self.assertEqual([calls[i].args[2] for i in bursts], [1, 1])
        enabled = [
            i for i, c in enumerate(calls) if c[0] == "src.pg.set_state" and c.args == (1, True)
        ]
        self.assertEqual(len(enabled), 1)
        self.assertLess(bursts[0], enabled[0])
        self.assertLess(enabled[0], bursts[1])
        self.assertEqual(ctx.tic.discard_pending.call_count, 1)
        for i, call in enumerate(calls):
            if call[0] in ("tic.discard_pending", "tic.send", "tic.set_divider", "tic.set_slope"):
                self.assertLess(i, bursts[0])
            elif call[0] in ("src.pg.set_period", "src.pg.set_width", "src.pg.set_delay"):
                self.assertLess(i, enabled[0], "source timing reconfigured after capture started")
        self.assertEqual(ctx.src.pg.set_width.call_args.args, (1, 0.75))


def ring_backlog(channel=1):
    prefix = [(i * regression.FINITE_SPACING_NS, "+") for i in range(regression.RING_PREFIX_PULSES)]
    probe = [
        (tstest.NS + (3 * i + 2) * regression.FINITE_SPACING_NS, "+")
        for i in range(regression.RING_PROBE_PULSES // regression.RING_PROBE_DIVIDER)
    ]
    return tstest.Capture("binary", chans={channel: prefix + probe})


class RingPressureTests(unittest.TestCase):
    def score(self, cap):
        ph = tstest.Phase()
        with redirect_stdout(io.StringIO()):
            regression._expect_ring_backlog(ph, cap, 1)
        return ph.ok

    def test_complete_backlog_passes(self):
        self.assertTrue(self.score(ring_backlog()))

    def test_missing_prefix_and_probe_records_fail(self):
        for index in (500, regression.RING_PREFIX_PULSES + 100):
            cap = ring_backlog()
            del cap.chans[1][index]
            with self.subTest(index=index):
                self.assertFalse(self.score(cap))

    def test_missing_or_empty_preload_cannot_pass(self):
        for records in ([], ring_backlog().chans[1][regression.RING_PREFIX_PULSES :]):
            with self.subTest(count=len(records)):
                self.assertFalse(self.score(tstest.Capture("binary", chans={1: records})))

    def test_duplicate_and_off_grid_records_fail(self):
        for index in (500, regression.RING_PREFIX_PULSES + 100):
            for duplicate in (False, True):
                cap = ring_backlog()
                stamp, pol = cap.chans[1][index]
                if duplicate:
                    cap.chans[1].insert(index, (stamp, pol))
                else:
                    cap.chans[1][index] = (stamp + 16, pol)
                with self.subTest(index=index, duplicate=duplicate):
                    self.assertFalse(self.score(cap))

    def test_loss_and_unexpected_channel_fail(self):
        for defect in ("overcapture", "ring overflow", "other channel", "polarity"):
            cap = ring_backlog()
            if defect == "other channel":
                cap.chans[2] = [(0, "+")]
            elif defect == "polarity":
                stamp, _ = cap.chans[1][500]
                cap.chans[1][500] = (stamp, "-")
            else:
                cap.loss[1] = [int(defect == "overcapture"), int(defect == "ring overflow")]
            with self.subTest(defect=defect):
                self.assertFalse(self.score(cap))

    def test_phase_preserves_backlog_and_divider_progress(self):
        for wire in regression.WIRES:
            for continuation_count in (0, 1, 2):
                events = []
                stage = 0
                stream_on = True
                ctx = SimpleNamespace(
                    ph=tstest.Phase(), src=Mock(), tic=Mock(), channel=3, wire=wire
                )

                def require_initial(*args, **kwargs):
                    self.assertEqual(stage, 0, "configuration or clear erased a live backlog")

                def divider(channel, value):
                    if stage:
                        self.assertEqual((stage, channel, value), (1, 3, 3))
                    events.append(("divider", channel, value))

                def stream(enabled):
                    nonlocal stream_on
                    if stage < 2:
                        self.assertFalse(enabled, "output enabled before the preload and probe")
                    stream_on = enabled

                def burst(channel, spacing, ncyc, rep_s):
                    nonlocal stage
                    self.assertEqual((channel, spacing, rep_s), (3, 1000, 60.0))
                    self.assertEqual(ncyc, (16000, 1148, 1)[stage])
                    self.assertEqual(stream_on, stage == 2)
                    if stage:
                        self.assertIn(("off", stage, 3), events)
                    stage += 1
                    events.append(("burst", stage))
                    return spacing

                def disable(channel, enabled):
                    self.assertEqual((channel, enabled), (3, False))
                    events.append(("off", stage, channel))

                def capture(tic, got_wire, duration, discard=True):
                    self.assertIs(tic, ctx.tic)
                    self.assertEqual(got_wire, wire)
                    self.assertFalse(discard, "capture must not marker-sync away the backlog")
                    self.assertTrue(stream_on)
                    self.assertIn(("off", stage, 3), events)
                    if stage == 2:
                        events.append(("drained",))
                        return ring_backlog(3)
                    self.assertEqual(stage, 3)
                    self.assertIn(("drained",), events)
                    return tstest.Capture(
                        wire, chans={3: [(2 * tstest.NS, "+")] * continuation_count}
                    )

                ctx.tic.send.side_effect = require_initial
                ctx.tic.discard_pending.side_effect = require_initial
                ctx.tic.reset.side_effect = require_initial
                ctx.tic.read_for.side_effect = AssertionError("read_for clears the backlog")
                ctx.tic.set_slope.side_effect = require_initial
                ctx.tic.set_serial_enabled.side_effect = require_initial
                ctx.tic.set_divider.side_effect = divider
                ctx.tic.set_stream_enabled.side_effect = stream
                ctx.src.off.side_effect = require_initial
                ctx.src.burst.side_effect = burst
                ctx.src.pg.set_state.side_effect = disable
                with self.subTest(wire=wire, continuation_count=continuation_count), patch.object(
                    tstest, "capture", side_effect=capture
                ), patch.object(regression.time, "sleep"), redirect_stdout(io.StringIO()):
                    regression.phase_divider_ring_pressure(ctx)
                self.assertEqual(ctx.ph.ok, continuation_count == 1)

    def test_source_deadline_failure_still_disables_active_channel(self):
        ctx = SimpleNamespace(src=Mock(), channel=3)
        ctx.src.burst.return_value = 1000
        with patch.object(regression.time, "sleep"), patch.object(
            regression.time, "monotonic", side_effect=[0, 5]
        ), self.assertRaisesRegex(RuntimeError, "deadline exceeded"):
            regression._finite_input_burst(ctx, 16000, 0.75)
        ctx.src.pg.set_state.assert_called_once_with(3, False)

    def test_source_configuration_failure_still_disables_active_channel(self):
        ctx = SimpleNamespace(src=Mock(), channel=2)
        ctx.src.burst.side_effect = RuntimeError("configuration failed")
        with self.assertRaisesRegex(RuntimeError, "configuration failed"):
            regression._finite_input_burst(ctx, 16000, 0.75)
        ctx.src.pg.set_state.assert_called_once_with(2, False)

    def test_source_burst_retains_default_and_accepts_long_repetition(self):
        pg = Mock()
        pg.get_error.return_value = '0,"No error"'
        pg.pulse_burst.return_value = 1000
        source = tstest.Source(pg)
        for rep in (None, 60.0):
            with self.subTest(rep_s=rep):
                if rep is None:
                    actual = source.burst(2, 1000, 16000)
                else:
                    actual = source.burst(2, 1000, 16000, rep_s=rep)
                self.assertEqual(actual, 1000)
                pg.pulse_burst.assert_called_with(2, 1000, 16000, rep_s=rep or 1.0)


class DfuTests(unittest.TestCase):
    """The DFU phases against a scripted unit: `after` lists what the unit reports once each
    update has finished, as (serial, version, settings)."""

    SERIAL = "LT4-0123456789ABCDEF01234567"
    HOME = "1.0.0-abcd1234"
    MARKER = "1.0.0-dfu-marker"
    RELEASE = "1.0.0-0ldc0de0"
    DEFAULTS = [("POS", "1")] * 4
    VERSIONS = {"home.bin": HOME, "marker.bin": MARKER, "releases/old.bin": RELEASE}

    @staticmethod
    def unit(serial_no, version, settings=None):
        tic = MagicMock()
        tic.__enter__.return_value = tic
        tic.idn.return_value = f"Lectrobox,LectroTIC-4,{serial_no},{version}"
        tic.settings = settings
        return tic

    def run_phase(
        self, phase, after, running=HOME, update=None, persist=None, why=None, releases=("old.bin",)
    ):
        """Returns (ctx.ph.ok, the images written in order, the mocks by name)."""
        update = update or Mock()
        mocks = SimpleNamespace(update=update, persist=persist or Mock(), restore=Mock())
        ctx = SimpleNamespace(ph=tstest.Phase(), port="/dev/ttyACM9")
        with patch.object(regression.dfuflash, "unavailable", return_value=why), patch.object(
            regression.dfuflash, "update", update
        ), patch.object(
            regression,
            "_build_firmware",
            side_effect=lambda build_dir, commit=None: "marker.bin" if commit else "home.bin",
        ), patch.object(
            regression, "_image_version", side_effect=self.VERSIONS.get
        ), patch.object(
            regression, "LectroTIC4", return_value=self.unit(self.SERIAL, running)
        ), patch.object(
            regression, "_reconnect", side_effect=[self.unit(*a) for a in after]
        ), patch.object(
            regression, "_read_cfg", side_effect=lambda tic: tic.settings
        ), patch.object(
            regression, "_persist_cfg", mocks.persist
        ), patch.object(
            regression, "_restore_defaults", mocks.restore
        ), patch.object(
            regression.glob, "glob", return_value=[f"releases/{r}" for r in releases]
        ), redirect_stdout(
            io.StringIO()
        ):
            phase(ctx)
        return ctx.ph.ok, [call.args[0] for call in update.call_args_list], mocks


class DfuUpdateTests(DfuTests):
    CFG = regression.NONDEFAULT_CFG

    def run_update(self, after=None, **kw):
        if after is None:
            after = [(self.SERIAL, self.MARKER, self.CFG), (self.SERIAL, self.HOME, self.CFG)]
        return self.run_phase(regression.phase_dfu_update, after, **kw)

    def test_round_trip_keeping_the_saved_settings_passes(self):
        ok, written, mocks = self.run_update()
        self.assertTrue(ok)
        self.assertEqual(written, ["marker.bin", "home.bin"])
        mocks.persist.assert_called_once_with(self.CFG)
        mocks.restore.assert_called_once_with()

    def test_update_that_leaves_the_old_version_running_fails(self):
        ok, written, _ = self.run_update(
            after=[(self.SERIAL, self.HOME, self.CFG), (self.SERIAL, self.HOME, self.CFG)]
        )
        self.assertFalse(ok)
        self.assertEqual(written, ["marker.bin", "home.bin"])

    def test_unit_that_stays_on_the_marker_fails(self):
        ok, _, _ = self.run_update(
            after=[(self.SERIAL, self.MARKER, self.CFG), (self.SERIAL, self.MARKER, self.CFG)]
        )
        self.assertFalse(ok)

    def test_settings_lost_by_either_update_fail(self):
        for lost in (0, 1):
            after = [(self.SERIAL, self.MARKER, self.CFG), (self.SERIAL, self.HOME, self.CFG)]
            after[lost] = after[lost][:2] + (self.DEFAULTS,)
            with self.subTest(lost_after_update=lost):
                ok, _, _ = self.run_update(after=after)
                self.assertFalse(ok)

    def test_a_different_unit_answering_fails(self):
        ok, _, _ = self.run_update(
            after=[
                ("LT4-FFFFFFFFFFFFFFFFFFFFFFFF", self.MARKER, self.CFG),
                (self.SERIAL, self.HOME, self.CFG),
            ]
        )
        self.assertFalse(ok)

    def test_failed_first_update_still_brings_the_unit_home(self):
        update = Mock(side_effect=[RuntimeError("dfu-util did not complete the download"), None])
        ok, written, mocks = self.run_update(
            after=[(self.SERIAL, self.HOME, self.CFG)], update=update
        )
        self.assertFalse(ok)
        self.assertEqual(written, ["marker.bin", "home.bin"])
        mocks.restore.assert_called_once_with()

    def test_unit_on_other_firmware_is_skipped_untouched(self):
        update = Mock()
        with self.assertRaisesRegex(regression.PhaseSkip, "would not restore"):
            self.run_update(running="0.9.0-deadbeef", update=update)
        update.assert_not_called()

    def test_missing_dfu_util_is_skipped_untouched(self):
        update = Mock()
        with self.assertRaisesRegex(regression.PhaseSkip, "not installed"):
            self.run_update(update=update, why="dfu-util is not installed")
        update.assert_not_called()


class DfuUpgradeTests(DfuTests):
    CFG = regression.UPGRADE_CFG

    def run_upgrade(self, after=None, **kw):
        if after is None:
            after = [(self.SERIAL, self.RELEASE, None), (self.SERIAL, self.HOME, self.CFG)]
        return self.run_phase(regression.phase_dfu_upgrade, after, **kw)

    def test_settings_saved_by_the_release_carrying_over_passes(self):
        ok, written, mocks = self.run_upgrade()
        self.assertTrue(ok)
        self.assertEqual(written, ["releases/old.bin", "home.bin"])
        mocks.persist.assert_called_once_with(self.CFG)
        mocks.restore.assert_called_once_with()

    def test_every_release_is_upgraded_from(self):
        versions = dict(self.VERSIONS, **{"releases/older.bin": "0.9.0-0lder000"})
        after = [
            (self.SERIAL, self.RELEASE, None),
            (self.SERIAL, self.HOME, self.CFG),
            (self.SERIAL, "0.9.0-0lder000", None),
            (self.SERIAL, self.HOME, self.CFG),
        ]
        with patch.object(self, "VERSIONS", versions):
            ok, written, mocks = self.run_upgrade(after=after, releases=("old.bin", "older.bin"))
        self.assertTrue(ok)
        self.assertEqual(
            written, ["releases/old.bin", "home.bin", "releases/older.bin", "home.bin"]
        )
        self.assertEqual(mocks.persist.call_count, 2)

    def test_settings_the_new_firmware_does_not_load_fail(self):
        ok, _, _ = self.run_upgrade(
            after=[(self.SERIAL, self.RELEASE, None), (self.SERIAL, self.HOME, self.DEFAULTS)]
        )
        self.assertFalse(ok)

    def test_settings_left_by_another_phase_do_not_pass_for_the_releases(self):
        self.assertTrue(
            all(a != b for a, b in zip(regression.UPGRADE_CFG, regression.NONDEFAULT_CFG))
        )
        ok, _, _ = self.run_upgrade(
            after=[
                (self.SERIAL, self.RELEASE, None),
                (self.SERIAL, self.HOME, regression.NONDEFAULT_CFG),
            ]
        )
        self.assertFalse(ok)

    def test_failed_step_down_still_brings_the_unit_home(self):
        update = Mock(side_effect=[RuntimeError("dfu-util did not complete the download"), None])
        ok, written, mocks = self.run_upgrade(
            after=[(self.SERIAL, self.HOME, self.DEFAULTS)], update=update
        )
        self.assertFalse(ok)
        self.assertEqual(written, ["releases/old.bin", "home.bin"])
        mocks.persist.assert_not_called()

    def test_release_that_cannot_save_fails_and_the_unit_still_comes_home(self):
        ok, written, _ = self.run_upgrade(
            after=[(self.SERIAL, self.RELEASE, None), (self.SERIAL, self.HOME, self.DEFAULTS)],
            persist=Mock(side_effect=RuntimeError("no reply")),
        )
        self.assertFalse(ok)
        self.assertEqual(written, ["releases/old.bin", "home.bin"])

    def test_no_released_images_is_skipped_untouched(self):
        update = Mock()
        with self.assertRaisesRegex(regression.PhaseSkip, "no released images"):
            self.run_upgrade(update=update, releases=())
        update.assert_not_called()


def sync_capture(slip_at_ns=(), pulses=4000):
    """Four coincident channels at the regression period, as timestamped by a device whose clock
    loses one reference period at each instant in slip_at_ns."""
    stamps = [
        i * regression.PERIOD_NS
        - tstest.REF_PERIOD_NS * sum(t < i * regression.PERIOD_NS for t in slip_at_ns)
        for i in range(pulses)
    ]
    return tstest.Capture("binary", chans={c: [(t, "+") for t in stamps] for c in tstest.CHANNELS})


class ClockSlipTests(unittest.TestCase):
    LED_CYCLE_NS = round(tstest.LED_CYCLE_S * tstest.NS)

    def score(self, cap):
        ph = tstest.Phase()
        out = io.StringIO()
        with redirect_stdout(out):
            tstest.expect_no_clock_slips(ph, cap, regression.PERIOD_NS)
        return ph.ok, out.getvalue()

    def test_a_steady_clock_passes(self):
        ok, out = self.score(sync_capture())
        self.assertTrue(ok)
        self.assertNotIn("DIAG", out)

    def test_slips_at_one_point_of_the_led_cycle_are_blamed_on_the_leds(self):
        slips = [k * self.LED_CYCLE_NS + 10_200_000 for k in (1, 2, 5)]
        ok, out = self.score(sync_capture(slips))
        self.assertFalse(ok)
        self.assertIn("3 slips", out)
        self.assertIn("10.5 ms into the device's 200 ms LED cycle", out)
        self.assertIn("when its LEDs switch", out)

    def test_slips_spread_across_the_led_cycle_are_not_blamed_on_the_leds(self):
        ok, out = self.score(sync_capture([13_000_000, 371_000_000, 655_000_000]))
        self.assertFalse(ok)
        self.assertIn("3 slips", out)
        self.assertIn("spread across the device's LED cycle", out)

    def test_one_slip_fails_without_a_cause(self):
        ok, out = self.score(sync_capture([410_200_000]))
        self.assertFalse(ok)
        self.assertIn("1 slip of", out)
        self.assertIn("too few to place", out)

    def test_a_gained_reference_cycle_is_a_slip_too(self):
        cap = sync_capture()
        for c in tstest.CHANNELS:
            cap.chans[c] = [
                (t + tstest.REF_PERIOD_NS * (i >= 700), pol)
                for i, (t, pol) in enumerate(cap.chans[c])
            ]
        self.assertFalse(self.score(cap)[0])

    def test_a_missed_pulse_is_not_a_clock_slip(self):
        cap = sync_capture()
        for c in tstest.CHANNELS:
            del cap.chans[c][700]
        self.assertTrue(self.score(cap)[0])

    def test_phase_drives_every_channel_and_watches_whole_led_cycles(self):
        ctx = SimpleNamespace(ph=tstest.Phase(), src=Mock(), tic=Mock())
        with patch.object(tstest, "capture", return_value=sync_capture()) as capture, patch.object(
            regression.time, "sleep"
        ), redirect_stdout(io.StringIO()):
            regression.phase_clock_slip(ctx)
        self.assertTrue(ctx.ph.ok)
        ctx.src.sync.assert_called_once_with({c: 0 for c in tstest.CHANNELS}, regression.PERIOD_NS)
        self.assertEqual(
            capture.call_args.args[1:],
            ("binary", regression.CLOCK_SLIP_LED_CYCLES * tstest.LED_CYCLE_S),
        )
        (pd,) = [pd for pd in regression.PHASES if pd.fn is regression.phase_clock_slip]
        self.assertTrue(pd.label == "clock slip" and pd.wires is None and not pd.per_channel)

    def test_phase_fails_a_slipping_unit(self):
        ctx = SimpleNamespace(ph=tstest.Phase(), src=Mock(), tic=Mock())
        slips = [k * self.LED_CYCLE_NS + 10_200_000 for k in range(1, 6)]
        with patch.object(tstest, "capture", return_value=sync_capture(slips)), patch.object(
            regression.time, "sleep"
        ), redirect_stdout(io.StringIO()):
            regression.phase_clock_slip(ctx)
        self.assertFalse(ctx.ph.ok)


class DfuRegistrationTests(unittest.TestCase):
    def test_both_run_once_after_the_port_is_released_without_a_probe(self):
        for fn, label in (
            (regression.phase_dfu_update, "dfu update"),
            (regression.phase_dfu_upgrade, "dfu upgrade"),
        ):
            (pd,) = [pd for pd in regression.PHASES if pd.fn is fn]
            with self.subTest(label=label):
                self.assertEqual(pd.label, label)
                self.assertTrue(pd.releases_port and pd.wires is None and not pd.per_channel)
                self.assertFalse(pd.needs_bmp)

    def test_every_release_fixture_names_its_version(self):
        images = regression.glob.glob(regression.os.path.join(regression.RELEASES_DIR, "*.bin"))
        self.assertTrue(images)
        for image in images:
            with self.subTest(image=image):
                self.assertIn(regression._image_version(image), image)

    def test_image_version_comes_from_the_boot_banner(self):
        image = b"\x00\x20\x00\x08# Starting LectroTIC-4, version 1.0.0-abcd1234-dirty\n\x00junk"
        with patch("builtins.open", unittest.mock.mock_open(read_data=image)):
            self.assertEqual(regression._image_version("fw.bin"), "1.0.0-abcd1234-dirty")
        with patch("builtins.open", unittest.mock.mock_open(read_data=b"no banner here")):
            with self.assertRaisesRegex(RuntimeError, "no version banner"):
                regression._image_version("fw.bin")


if __name__ == "__main__":
    unittest.main()
