#!/usr/bin/env python3

"""Configure a LectroTIC-4 over its USB CDC SCPI interface.

CLI usage examples:
  tsctl.py idn
  tsctl.py slope 0 NEG
  tsctl.py slope 1          # query
  tsctl.py div 2 100
  tsctl.py format binary
  tsctl.py reset
  tsctl.py raw '*IDN?'
  tsctl.py stream
  tsctl.py --port /dev/ttyACM1 slope 0 BOTH

As a library, open a LectroTIC4 instance and call methods on it. Records are always transferred
in the device's 8-byte binary wire format and decoded for you; query()/get_*() briefly silence
the stream so SCPI responses come back clean.

  from tsctl import LectroTIC4

  # Autodetects by USB VID/PID (pass port="/dev/ttyACM1" to override).
  with LectroTIC4() as tic:
      print(tic.idn())                         # "Lectrobox,LectroTIC-4,..."
      tic.reset()                              # *RST

      # Per-channel input configuration (channel ∈ 0..3).
      tic.set_slope(0, "POS")                  # rising edges only
      tic.set_slope(1, "NEG")                  # falling edges only
      tic.set_slope(2, "BOTH")                 # every transition
      tic.set_divider(0, 100)                  # report every 100th edge

      # Read configuration back.
      print(tic.get_slope(0))                  # "POS"
      print(tic.get_divider(0))                # "100"

      # Capture for 5 seconds (loops forever via iter_records()).
      for r in tic.read_for(5.0):
          print(f"ch {r.channel}: t = {r.seconds}.{r.nanoseconds:09d} s "
                f"({r.polarity})")

      # Latched-error access for diagnostics.
      tic.clear_errors()                       # *CLS
      print(tic.get_error())                   # "0,\"No error\""

      # Escape hatches for raw SCPI.
      tic.send("FOO:BAR 1")                    # no response read
      print(tic.query("FOO:BAR?"))             # returns one line
"""

import argparse
from collections import namedtuple
import math
import os
import queue
import serial
import serial.tools.list_ports
import struct
import sys
import threading
import time

# iter_records / read_for yield one of four record types; the caller distinguishes them with
# isinstance:
#
#   Timestamp     -- a captured edge. `seconds`/`nanoseconds` are
#                    integers (whole seconds since boot plus the
#                    0..999_999_999 ns within it), kept separate on
#                    purpose: a 64-bit float can't hold enough distinct
#                    nanoseconds to survive runs past ~104 days.
#                    `polarity` is the hardware-latched edge direction:
#                    '+' rising, '-' falling -- the same character the
#                    text wire format appends to each line.
#   PulsesLost    -- the device dropped edges on `channel`:
#                    `overcaptures` arrived too close together to
#                    record, `buf_overflows` were lost to a full ring
#                    (each saturates at 65535). The binary-stream
#                    equivalent of the text "# ch<N>: ..." line.
#   OutputCleared -- an OUTPut:CLEar took effect (the device's ring and
#                    in-flight TX were dropped). The binary equivalent
#                    of the "# output cleared" sync marker.
#   OscillatorFailure -- the 10 MHz reference failed; the device has
#                    halted and emits nothing further until reset. The
#                    binary equivalent of the "# FATAL ..." line.
Timestamp = namedtuple("Timestamp", "channel seconds nanoseconds polarity")
PulsesLost = namedtuple("PulsesLost", "channel overcaptures buf_overflows")
OutputCleared = namedtuple("OutputCleared", [])
OscillatorFailure = namedtuple("OscillatorFailure", [])
# A timestamped line from the auxiliary serial input (1.024 us timestamp resolution).
SerialLine = namedtuple("SerialLine", "seconds nanoseconds text")
SerialLinesLost = namedtuple("SerialLinesLost", "count")

TIMESTAMPER_VID = 0x1209  # pid.codes
TIMESTAMPER_PID = 0x71C4  # LectroTIC-4
IDN_PREFIX = "Lectrobox,LectroTIC-4"

NS = 1_000_000_000

# Largest value INPut<n>:DIVider accepts.
MAX_DIVIDER = 2**32 - 1

# Total record-rate budget, shared by however many channels a measurement watches: a gate's record
# allowance is TOTAL_BUDGET_HZ * gate_s, split evenly among its channels. 40 k records/s is well
# under the instrument's sustained ceiling (~100 k/s), so a gate that fits its budget is guaranteed
# loss-free; one that crosses it is abandoned and the offending channels' dividers doubled (see
# LectroTIC4.measure_by_channel / autorange_and_acquire). Decimation costs nothing in measurement
# quality -- every record still carries a full-resolution hardware timestamp.
TOTAL_BUDGET_HZ = 40_000

# How long a read of the port waits for more bytes before returning what it has. At low data
# rates a reader hands data on in pieces this long, so bytes can sit in a read under way for
# up to this long before anything downstream sees them.
READ_CHUNK_S = 0.05

# counter word: [31:30] channel, [29] edge polarity (timestamps: 1 = rising '+', 0 = falling '-';
# special records: 0), [28] special-message flag, [27:0] tick value (max 249,999,999). Mask ticks
# with the 28-bit value mask so the flag bits never leak into the nanoseconds.
#
# For normal timestamp records, bits [31:29] are a direct channel/edge index: counter >> 29 ==
# channel * 2 + (rising ? 1 : 0).
_BINARY_RECORD_LEN = 8
_NS_PER_TICK = 4
_COUNTER_POLARITY_BIT = 1 << 29
_COUNTER_VALUE_MASK = 0x0FFFFFFF
# counter [28] set => the record is a special message, not a timestamp; [7:0] is then the message
# type and the seconds word its payload.
_COUNTER_SPECIAL_BIT = 1 << 28
_COUNTER_MSGTYPE_MASK = 0xFF
_MSG_OUTPUT_CLEARED = 0
_MSG_PULSES_LOST = 1
_MSG_OSC_FAIL = 2
# Serial line: counter [27:8] are the timestamp's tick bits [27:8]; the record is followed by
# ceil((1 + len) / 8) zero-padded 8-byte groups holding one length byte then `len` line bytes.
_MSG_SERIAL_LINE = 3
_MSG_SERIAL_LOST = 4
_COUNTER_SERIAL_TICK_MASK = 0x0FFFFF00
# The OUTPUT_CLEARED record is a fixed 8-byte pattern (channel 0, special bit, type 0, zero payload)
# -- the binary-mode framing anchor.
_OUTPUT_CLEARED_BYTES = (0).to_bytes(4, "little") + (
    _COUNTER_SPECIAL_BIT | _MSG_OUTPUT_CLEARED
).to_bytes(4, "little")


def _decode_chunks(chunks):
    """Yield stream records decoded from an iterable of byte chunks. 8-byte record alignment is
    carried across chunk boundaries; a trailing partial record is held for the next chunk.

    The timestamp arm of the loop runs >100k times per second when the device streams at full
    rate, so it is written for CPython speed: struct.iter_unpack for the field splits, and no
    intermediate
    locals on the hot (non-special) arm."""
    leftover = b""
    # In-progress serial line: header timestamp, bytes gathered so far, payload bytes still owed
    # (-1 = the next group carries the length byte). Payload groups are raw text, so they must be
    # intercepted before record interpretation.
    serial_hdr = None
    serial_buf = b""
    serial_need = 0
    for data in chunks:
        if leftover:
            data = leftover + data
        end = len(data) & ~(_BINARY_RECORD_LEN - 1)
        for sec, cnt in struct.iter_unpack("<II", memoryview(data)[:end]):
            if serial_need:
                raw = struct.pack("<II", sec, cnt)
                if serial_need == -1:
                    groups = (1 + raw[0] + 7) // 8
                    serial_buf = raw
                    serial_need = (groups - 1) * 8
                else:
                    serial_buf += raw
                    serial_need -= 8
                if serial_need == 0:
                    yield SerialLine(
                        serial_hdr[0],
                        serial_hdr[1],
                        serial_buf[1 : 1 + serial_buf[0]].decode("ascii", "replace"),
                    )
                continue
            if cnt & _COUNTER_SPECIAL_BIT:
                msgtype = cnt & _COUNTER_MSGTYPE_MASK
                if msgtype == _MSG_OUTPUT_CLEARED:
                    yield OutputCleared()
                elif msgtype == _MSG_PULSES_LOST:
                    yield PulsesLost(cnt >> 30, sec & 0xFFFF, sec >> 16)
                elif msgtype == _MSG_OSC_FAIL:
                    yield OscillatorFailure()
                elif msgtype == _MSG_SERIAL_LINE:
                    serial_hdr = (sec, (cnt & _COUNTER_SERIAL_TICK_MASK) * _NS_PER_TICK)
                    serial_need = -1
                elif msgtype == _MSG_SERIAL_LOST:
                    yield SerialLinesLost(sec)
                # unknown special types: skip (forward-compatible)
            else:
                yield Timestamp(
                    cnt >> 30,
                    sec,
                    (cnt & _COUNTER_VALUE_MASK) * _NS_PER_TICK,
                    "+" if cnt & _COUNTER_POLARITY_BIT else "-",
                )
        leftover = bytes(data[end:])


def autodetect_port():
    """Return the device path of the (single) attached LectroTIC-4."""
    candidates = [
        p.device
        for p in serial.tools.list_ports.comports()
        if p.vid == TIMESTAMPER_VID and p.pid == TIMESTAMPER_PID
    ]
    if not candidates:
        sys.exit(
            f"No LectroTIC-4 found (VID:PID "
            f"{TIMESTAMPER_VID:04x}:{TIMESTAMPER_PID:04x}). "
            f"Try --port."
        )
    matches = []
    for dev in candidates:
        try:
            ser = serial.Serial(dev, timeout=0.5)
        except serial.SerialException as e:
            print(f"  {dev}: {e}", file=sys.stderr)
            continue
        try:
            # Quiet stream so the *IDN? response comes back clean.
            ser.write(b"OUTP:STAT OFF\n")
            ser.flush()
            _drain_raw(ser)
            ser.write(b"*IDN?\n")
            ser.flush()
            idn = ser.readline().decode(errors="replace").strip()
            if idn.startswith(IDN_PREFIX):
                matches.append(dev)
        except (serial.SerialException, TimeoutError) as e:
            print(f"  {dev}: {e}", file=sys.stderr)
        finally:
            ser.close()
    if not matches:
        sys.exit(
            "Found device(s) at the LectroTIC-4 VID:PID but none "
            "answered *IDN? as a LectroTIC-4."
        )
    if len(matches) > 1:
        sys.exit(f"Multiple LectroTIC-4s found: {matches}. Use --port.")
    return matches[0]


def _drain_raw(ser, quiet_s=0.1, max_s=1.0):
    """Drain a silenced stream until quiet_s passes without data. Raise TimeoutError if max_s
    elapses without reaching quiet; proceeding then could mistake old stream bytes for a reply.
    The caller's serial timeout is preserved."""
    now = time.monotonic()
    deadline = now + max_s
    quiet_deadline = now + quiet_s
    saved = ser.timeout
    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError(f"Timestamp stream did not become quiet within {max_s:g} s")
            # A scheduling pause is not evidence of silence: poll once even if the quiet
            # deadline has already passed, so newly queued bytes are not mistaken for a reply.
            ser.timeout = min(0.05, max(0.0, quiet_deadline - now), deadline - now)
            data = ser.read(4096)
            if data:
                quiet_deadline = time.monotonic() + quiet_s
            elif time.monotonic() >= quiet_deadline:
                return
    finally:
        ser.timeout = saved


class LectroTIC4:
    """A connected LectroTIC-4. Pass port=... to override autodetect. Use as a context manager
    (preferred) or call close() explicitly.

    Connecting does not change device state. The library transfers records only in the binary
    wire format: a streaming read puts the device in BIN, and close() restores whatever format it
    was in before the first stream. A handle that never streams never touches the format. The
    `format` command is a passthrough for setting/querying the device's FORM:DATA (for other
    tools that read
    the port) and persists."""

    # Device wire format captured before the first streaming read, so close() can restore it. None
    # until a stream has been started.
    _restore_format = None

    def __init__(self, port=None, timeout=0.5):
        self._ser = serial.Serial(port or autodetect_port(), timeout=timeout)
        # Ask for a deep OS receive buffer where the platform allows it (Windows SetupComm; POSIX
        # has no equivalent and its ~64 KB tty buffer is fixed). The streaming reader thread is the
        # real defense against overflow; this just widens the margin.
        set_buffer_size = getattr(self._ser, "set_buffer_size", None)
        if set_buffer_size is not None:
            try:
                set_buffer_size(rx_size=1 << 20)
            except OSError:
                pass
        # The library's contract is that streaming is on at entry and at exit. query() briefly
        # disables the stream so a response comes back clean; _stream_on tracks that so query() can
        # skip the toggle when a caller has deliberately silenced the stream.
        self._stream_on = True
        self.send("OUTP:STAT ON")
        self.reset_input_buffer()

    # ---- Lifecycle ----------------------------------------------------

    @property
    def port(self):
        return self._ser.port

    @property
    def usb_serial(self):
        """The USB iSerialNumber the OS sees for this device (the STM32 96-bit unique ID as hex);
        should equal the serial field of *IDN?. None if it can't be read.

        We already know our port; this is only a metadata lookup for it. pyserial surfaces USB
        descriptor fields solely through the port list (no handle-/path-keyed accessor), so we
        pick our known port's row out of comports(), resolving aliases such as /dev/serial/by-id
        to the device paths reported by the OS."""
        port = os.path.realpath(self._ser.port)
        return next(
            (
                p.serial_number
                for p in serial.tools.list_ports.comports()
                if os.path.realpath(p.device) == port
            ),
            None,
        )

    def close(self):
        """Restore streaming to ON (the library's documented default). If this handle ever streamed,
        also put the wire format back to what the device had before the first stream. Slope and
        divider
        are left exactly as the caller set them. Then release the port."""
        try:
            if not self._stream_on:
                self.set_stream_enabled(True)
            if self._restore_format is not None:
                self.send(f"FORM:DATA {self._restore_format}")
        except Exception:
            pass
        self._ser.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- Low-level SCPI I/O -------------------------------------------

    def send(self, cmd):
        """Send a single SCPI command (newline appended)."""
        self._ser.write((cmd + "\n").encode())
        self._ser.flush()

    def reset_input_buffer(self, settle_s=0.2):
        """Wait settle_s, then discard the OS-level RX buffer. This does not synchronize with the
        device: bytes already queued in its transport can still arrive afterward. Use
        discard_pending() when a fresh, aligned capture boundary is needed."""
        time.sleep(settle_s)
        self._ser.reset_input_buffer()

    def query(self, cmd):
        """Send a query and read one line of response. If streaming is on (the normal state),
        briefly disable it so the response is not interleaved with timestamp output, then
        re-enable. If the caller has explicitly silenced the stream for a series of
        queries, leave it silent."""
        toggle = self._stream_on
        saved_timeout = self._ser.timeout
        try:
            if toggle:
                self.send("OUTP:STAT OFF")
            # Drain bytes already queued in the transport, including delayed fragments in either
            # wire format. Do not clear the device's capture backlog or divider phase.
            _drain_raw(self._ser)
            self.send(cmd)
            self._ser.timeout = 0.5
            line = self._ser.readline()
            if not line.endswith(b"\n"):
                raise TimeoutError(f"No complete response to {cmd!r} within 0.5 s")
            return line.decode(errors="replace").strip()
        finally:
            self._ser.timeout = saved_timeout
            if toggle:
                self.send("OUTP:STAT ON")

    def read_raw(self, duration_s):
        """Read whatever bytes arrive for duration_s seconds and return them. Does not parse,
        decode, or enable streaming -- useful for
        verifying that the device is silent (e.g. while OUTP:STAT is OFF)."""
        self._ser.timeout = READ_CHUNK_S
        deadline = time.monotonic() + duration_s
        out = bytearray()
        while time.monotonic() < deadline:
            chunk = self._ser.read(4096)
            if chunk:
                out += chunk
        return bytes(out)

    # ---- SCPI conveniences --------------------------------------------

    def idn(self):
        return self.query("*IDN?")

    def reset(self):
        """*RST: the device returns to its defaults (TEXT wire format,
        streaming on). Sync the streaming-state cache to match."""
        self.send("*RST")
        self._stream_on = True

    def save(self):
        """CONFig:SAVE: persist the current channel config (slope + divider) to flash so it survives
        power loss. The device masks interrupts for the flash write, so pulses arriving during
        the
        save are lost -- issue it only when not relying on capture."""
        self.send("CONF:SAVE")

    def _sync_to_marker(self):
        """Silence the stream and drain the host's input up to and including the firmware's clear
        marker, leaving the device quiescent with nothing buffered on either side.

            1. silence the stream (so nothing emits after the marker)
            2. send OUTPut:CLEar; the firmware clears its ring + the
               in-flight TX half and emits its clear marker -- the
               "# output cleared\\n" text line in TEXT format, or the
               fixed 8-byte OUTPUT_CLEARED record in BIN format
            3. read bytes until that marker appears, dropping everything
               before it -- including any partial binary record

        This is the framing anchor: after this returns the device is silent and aligned, so the
        next byte it emits once streaming is re-enabled is the first byte of a fresh whole
        record.
        """
        self.set_stream_enabled(False)
        self.send("OUTP:CLE")

        # The device emits exactly one marker, in whatever format it's in -- the text line or the
        # 8-byte binary record. Scan for both rather than asking the device which (an in-band format
        # query is unreadable amid a 100 kHz binary flood).
        text_marker = b"# output cleared\n"
        bin_marker = _OUTPUT_CLEARED_BYTES
        buf = bytearray()
        # Short timeout so the read returns promptly with whatever's in the OS RX buffer; we don't
        # want to wait for a full 4096-byte chunk when the marker is the last thing the device
        # emits.
        self._ser.timeout = 0.01
        deadline = time.monotonic() + 1.0
        quiet_reads = 0
        while True:
            chunk = self._ser.read(4096)
            if chunk:
                buf += chunk
                quiet_reads = 0
            else:
                quiet_reads += 1
            # The stream was silenced before the clear, so the device emits nothing after its
            # marker: the real marker is the one that ends the input. The same byte pattern can
            # occur inside stale stream data at any alignment; that one is followed by more data
            # (at least the real marker), so insisting on silence after it rejects the false
            # match and keeps the next capture aligned to a record boundary.
            if quiet_reads >= 2 and (buf.endswith(text_marker) or buf.endswith(bin_marker)):
                return
            if time.monotonic() > deadline:
                raise RuntimeError(
                    "OUTP:CLE did not produce its marker within 1 s — " "is the device responsive?"
                )

    def discard_pending(self, settle_s=0.0):
        """Drop everything currently in flight so the next read sees only post-discard records.
        Channel configuration is preserved. Synchronizes via the firmware marker (no sleeps); the
        prior stream state is restored.

        settle_s additionally discards the first settle_s seconds of NEW data. Use it after
        reconfiguring the pulse source: a generator mid-transition can emit a glitch or pause,
        and records captured during that transient are post-discard by
        time but pre-change by intent."""
        was_on = self._stream_on
        self._sync_to_marker()
        if settle_s > 0:
            self.set_stream_enabled(True)
            self.read_raw(settle_s)
            self._sync_to_marker()
        if was_on:
            self.set_stream_enabled(True)

    def clear_errors(self):
        self.send("*CLS")

    def get_error(self):
        return self.query("SYST:ERR?")

    def set_slope(self, channel, slope):
        self.send(f"INP{channel}:SLOP {slope.upper()}")

    def get_slope(self, channel):
        return self.query(f"INP{channel}:SLOP?")

    def set_divider(self, channel, n):
        self.send(f"INP{channel}:DIV {n}")

    def get_divider(self, channel):
        return self.query(f"INP{channel}:DIV?")

    def set_serial_baud(self, baud):
        self.send(f"SER:BAUD {baud}")

    def get_serial_baud(self):
        return int(self.query("SER:BAUD?"))

    def set_serial_enabled(self, on):
        self.send(f"SER:STAT {'ON' if on else 'OFF'}")

    def get_serial_enabled(self):
        return self.query("SER:STAT?") == "1"

    def set_stream_enabled(self, on):
        """Enable or disable continuous timestamp output. Normally the library manages this for you
        (queries briefly disable, exit re-enables); call this only to explicitly silence the
        device
        in the middle of a session, e.g. for behavioral testing."""
        self.send(f"OUTP:STAT {'ON' if on else 'OFF'}")
        self._stream_on = bool(on)

    def get_stream_enabled(self):
        """Returns the host-side cached stream state. Avoids querying OUTP:STAT? on the wire (which
        query() would itself toggle and
        thus return a misleading answer)."""
        return self._stream_on

    # ---- Streaming (binary wire format only) --------------------------

    def _begin_stream(self):
        # Records are consumed only in the 8-byte binary wire format, which has no self-framing.
        # Capture the device's current format first (so close() can restore it), select BIN, then
        # use the marker sync to establish a clean record boundary: after _sync_to_marker the device
        # is silent and aligned, so enabling the stream yields whole 8-byte records from byte 0.
        if self._restore_format is None:
            fmt = self.query("FORM:DATA?").strip().upper()
            self._restore_format = "BIN" if fmt.startswith("BIN") else "TEXT"
        self.send("FORM:DATA BIN")
        self._sync_to_marker()
        self.set_stream_enabled(True)

    def _reader_main(self, q, stop):
        """Reader-thread body: move bytes from the serial port into the queue as fast as they
        arrive. No decoding happens here, so this thread never falls behind the wire. A port
        error is put on the queue for the decoding side to re-raise: a dying reader must fail the
        read loudly, since a silently truncated capture could
        otherwise pass for a complete one and measure wrong."""
        self._ser.timeout = READ_CHUNK_S
        try:
            while not stop.is_set():
                data = self._ser.read(65536)
                if data:
                    q.put(data)
        except Exception as e:
            q.put(e)

    def _queued_chunks(self, q, deadline):
        """Yield byte chunks from the reader queue until the deadline passes (forever if None), then
        drain whatever the reader had already buffered so the window's full capture is decoded. A
        reader-thread error found on the queue -- even during the post-deadline drain -- is
        re-raised here, in the consumer's
        thread."""
        while deadline is None or time.monotonic() < deadline:
            try:
                chunk = q.get(timeout=0.05)
            except queue.Empty:
                continue
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk
        while True:
            try:
                chunk = q.get_nowait()
            except queue.Empty:
                return
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def _stream_records(self, deadline):
        """Decode and yield stream records, with the port serviced by a dedicated reader thread that
        does nothing but move bytes into an in-memory queue.

        The thread exists for a real performance reason: the device can emit records faster than
        Python can turn them into namedtuples (~114k records/s on the wire vs ~100k/s of inline
        decode), and the device has only ~180 ms of on-board buffering at full rate. If reading
        and decoding shared one loop, any decode shortfall or GC pause would stop the port reads,
        backpressure the device through the kernel's serial buffer, and overflow the device's
        ring -- real data loss, caused by the host. Splitting them means a slow consumer only
        delays decoding; the byte drain
        never stops, so the device never blocks on the host."""
        q = queue.SimpleQueue()
        stop = threading.Event()
        reader = threading.Thread(target=self._reader_main, args=(q, stop), daemon=True)
        reader.start()
        try:
            yield from _decode_chunks(self._queued_chunks(q, deadline))
        finally:
            stop.set()
            reader.join()

    def iter_records(self):
        """Yield record namedtuples forever; the caller breaks out."""
        self._begin_stream()
        return self._stream_records(None)

    def read_for(self, duration_s):
        """Like iter_records, but stop after duration_s wall-clock seconds even if the device is
        silent. Everything the device emitted within the window is yielded, even if decoding
        finishes
        after the window closes."""
        self._begin_stream()
        return self._stream_records(time.monotonic() + duration_s)

    def measure_by_channel(self, channels, gate_s, budget=None):
        """One bounded measurement, organized per channel.

        read_for is transport: it yields every raw record on the wire, for every channel, one at
        a time, and leaves all interpretation to the caller. measure_by_channel consumes that
        stream and returns a finished measurement instead: only the requested channels, each
        record reduced to an integer-nanosecond time plus polarity and grouped into per-channel
        lists, and device loss reports flattened to one `overrun` boolean. It is also
        budget-limited, not just time-limited: the measurement ABORTS the moment the requested
        channels' combined record count crosses `budget` (default TOTAL_BUDGET_HZ * gate_s), so
        probing a too-fast signal at a mis-ranged divider costs milliseconds, not gate_s -- the
        early abort is what makes autorange_and_acquire's binary search cheap.

        Returns (recs, overrun, aborted): recs maps each requested channel to its [(t_ns,
        polarity), ...] list. The measurement starts marker-synced, so every record was
        captured under the current divider settings."""
        if budget is None:
            budget = int(TOTAL_BUDGET_HZ * gate_s)
        recs = {ch: [] for ch in channels}
        total = 0
        overrun = aborted = False
        for r in self.read_for(gate_s):
            if isinstance(r, Timestamp):
                if r.channel in recs:
                    recs[r.channel].append((r.seconds * NS + r.nanoseconds, r.polarity))
                    total += 1
                    if total > budget:
                        aborted = True
                        break
            elif isinstance(r, PulsesLost):
                overrun = True
        return recs, overrun, aborted

    def autorange_and_acquire(self, channels, gate_s=0.35, max_gates=64):
        """Binary-search each channel's divider from 1 upward until every channel's gate fits its
        record budget (an over-budget gate aborts in milliseconds and doubles the offending
        dividers; an empty gate halves them back). Returns {channel: (freq_hz or None, divider)};
        freq None means no records arrived at divider 1 within one gate (the caller decides
        whether to stretch gates or report silence). The
        settled dividers are left programmed on the device."""
        limit = int(TOTAL_BUDGET_HZ * gate_s / len(channels))
        div = {ch: 1 for ch in channels}
        recs = {ch: [] for ch in channels}
        for _ in range(max_gates):
            for ch in channels:
                self.set_divider(ch, div[ch])
            recs, _, _ = self.measure_by_channel(channels, gate_s)
            changed = False
            for ch in channels:
                if len(recs[ch]) > limit:
                    div[ch] = min(MAX_DIVIDER, div[ch] * 2)
                    changed = True
                elif len(recs[ch]) < 2 and div[ch] > 1:
                    div[ch] //= 2
                    changed = True
            if not changed:
                break
        return {ch: (span_freq([t for t, _ in recs[ch]], div[ch])[0], div[ch]) for ch in channels}


# ---- Measurement utilities -------------------------------------------------


def span_freq(times_ns, divider):
    """Count-based frequency over a gate's full span: (n - 1) intervals against integer-ns
    endpoints. Order-independent (the span is min to max), so it accepts records in arrival
    order even where that is not time order. Returns (freq_hz, span_ns), or (None, 0) given
    fewer than two records."""
    if len(times_ns) < 2:
        return None, 0
    span_ns = max(times_ns) - min(times_ns)
    return divider * (len(times_ns) - 1) * NS / span_ns, span_ns


def format_freq(hz, span_ns):
    """Engineering-format `hz` with no more digits than the gate actually resolved: the span is
    known to about two timestamp ticks,
    so it distinguishes ~span/8ns steps."""
    sig = min(10, max(4, int(math.log10(max(span_ns, 100) / 8))))
    for unit, scale in (("MHz", 1e6), ("kHz", 1e3), ("Hz", 1.0)):
        if hz >= scale or unit == "Hz":
            value = hz / scale
            int_digits = max(1, int(math.log10(value)) + 1) if value >= 1 else 1
            return f"{value:.{max(0, sig - int_digits)}f} {unit}"


def format_time_ns(t_ns):
    """Engineering-format a time interval given in (possibly fractional) nanoseconds,
    with enough decimals in every unit to show the instrument's nanosecond digit
    (measured intervals are ns-exact, so "22.000 us" is honest where "22 us" hides
    three digits of real resolution)."""
    for unit, scale, decimals in (("s", 1e9, 9), ("ms", 1e6, 6), ("us", 1e3, 3), ("ns", 1.0, 0)):
        if abs(t_ns) >= scale or unit == "ns":
            return f"{t_ns / scale:.{decimals}f} {unit}"


def status(line):
    """Overwrite the current terminal line (live one-line display, used by the demo
    utilities). Transient by nature, so when stdout is not a terminal (a pipe or file,
    where in-place overwriting is impossible) it prints nothing; commit results with
    reading() instead."""
    if sys.stdout.isatty():
        print(f"\r{line:<96}", end="", flush=True)


def reading(line, live):
    """A committed reading from a demo utility: overwritten in place on a live terminal
    display, emitted as a plain line otherwise (--updates mode, pipes, files)."""
    if live and sys.stdout.isatty():
        status(line)
    else:
        print(line, flush=True)


# ---- CLI ------------------------------------------------------------------


def cmd_idn(tic, args):
    print(tic.idn())


def cmd_reset(tic, args):
    tic.reset()


def cmd_save(tic, args):
    tic.save()


def cmd_slope(tic, args):
    if args.value is None:
        print(tic.get_slope(args.channel))
    else:
        tic.set_slope(args.channel, args.value)


def cmd_div(tic, args):
    if args.n is None:
        print(tic.get_divider(args.channel))
    else:
        tic.set_divider(args.channel, args.n)


def cmd_format(tic, args):
    if args.value is None:
        print(tic.query("FORM:DATA?").strip())
    else:
        fmt = "BIN" if args.value.lower() in ("bin", "binary") else "TEXT"
        tic.send(f"FORM:DATA {fmt}")


def cmd_serial(tic, args):
    # Explicitly silence the stream: queries then don't interleave OUTP:STAT toggles, whose
    # success would clear the error latch before we can read it.
    tic.set_stream_enabled(False)
    if args.value is None:
        on = tic.get_serial_enabled()
        print(f"{'on' if on else 'off'} {tic.get_serial_baud()}")
    elif args.value.lower() == "off":
        tic.set_serial_enabled(False)
    else:
        tic.set_serial_baud(int(args.value))
        err = tic.get_error()
        if not err.startswith("0,"):
            sys.exit(f"device error: {err}")
        tic.set_serial_enabled(True)
    err = tic.get_error()
    if not err.startswith("0,"):
        sys.exit(f"device error: {err}")


def cmd_raw(tic, args):
    cmd = args.command
    if "?" in cmd:
        print(tic.query(cmd))
    else:
        tic.send(cmd)


def cmd_stream(tic, args):
    # Print each captured record as a plain ASCII line until ^C or the downstream pipe closes.
    try:
        for r in tic.iter_records():
            if isinstance(r, Timestamp):
                sys.stdout.write(f"{r.channel} {r.seconds}.{r.nanoseconds:09d} " f"{r.polarity}\n")
            elif isinstance(r, PulsesLost):
                sys.stdout.write(
                    f"# ch{r.channel}: {r.overcaptures} overcaptures, "
                    f"{r.buf_overflows} buf overflows\n"
                )
            elif isinstance(r, SerialLine):
                sys.stdout.write(f"S {r.seconds}.{r.nanoseconds:09d} {r.text}\n")
            elif isinstance(r, SerialLinesLost):
                sys.stdout.write(f"# serial: {r.count} lines dropped\n")
            elif isinstance(r, OutputCleared):
                sys.stdout.write("# output cleared\n")
            elif isinstance(r, OscillatorFailure):
                sys.stdout.write(
                    "# FATAL: External oscillator failure. "
                    "Connect a 10MHz source and press reset.\n"
                )
            sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        # Downstream closed the pipe (e.g. `tsctl stream | head`). Redirect stdout to /dev/null so
        # the interpreter's final flush doesn't raise again.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--port",
        default=None,
        help="Serial port (default: autodetect via USB VID/PID + " "*IDN? probe)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("idn", help="Read *IDN? identification string")
    sp.set_defaults(func=cmd_idn)

    sp = sub.add_parser("reset", help="Send *RST (defaults, streaming on)")
    sp.set_defaults(func=cmd_reset)

    sp = sub.add_parser(
        "save", help="CONF:SAVE -- persist channel " "config to flash (halts capture briefly)"
    )
    sp.set_defaults(func=cmd_save)

    sp = sub.add_parser("slope", help="Set or query input slope")
    sp.add_argument("channel", type=int, choices=[0, 1, 2, 3])
    sp.add_argument(
        "value",
        nargs="?",
        choices=["pos", "neg", "both", "POS", "NEG", "BOTH"],
        help="Omit to query",
    )
    sp.set_defaults(func=cmd_slope)

    sp = sub.add_parser("div", help="Set or query channel divider (>= 1)")
    sp.add_argument("channel", type=int, choices=[0, 1, 2, 3])
    sp.add_argument("n", nargs="?", type=int, help="Omit to query")
    sp.set_defaults(func=cmd_div)

    sp = sub.add_parser(
        "format", help="Set or query the wire format " "(persists after tsctl exits)"
    )
    sp.add_argument(
        "value",
        nargs="?",
        choices=["text", "binary", "bin", "TEXT", "BINARY", "BIN"],
        help="Omit to query",
    )
    sp.set_defaults(func=cmd_format)

    sp = sub.add_parser(
        "serial", help="Auxiliary serial input: query, enable at a baud rate, or disable"
    )
    sp.add_argument(
        "value", nargs="?", default=None, help="baud rate to enable at, 'off', or omit to query"
    )
    sp.set_defaults(func=cmd_serial)

    sp = sub.add_parser("raw", help="Send a raw SCPI command (queries auto-read)")
    sp.add_argument("command")
    sp.set_defaults(func=cmd_raw)

    sp = sub.add_parser(
        "stream",
        help="Forward timestamps to stdout until ^C "
        "(binary on the wire for throughput, printed "
        "as ASCII; device format restored on exit)",
    )
    sp.set_defaults(func=cmd_stream)

    args = p.parse_args()
    with LectroTIC4(args.port) as tic:
        args.func(tic, args)


if __name__ == "__main__":
    main()
