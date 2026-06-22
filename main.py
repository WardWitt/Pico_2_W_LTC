
import json
import network
import ntptime
import utime
import pico_timecode as pt
import _thread
from machine import Pin, mem32
from os import uname

# Load configuration from config.json
try:
    with open('config.json', 'r') as f:
        config = json.load(f)
except Exception as e:
    print("Failed to load config.json:", e)
    config = {}

# Pico2 uses different addressing
if uname().machine[23:] == 'RP2040':
    IO_BANK0_BASE = 0x40014000
else:
    IO_BANK0_BASE = 0x40028000
# ----------------------

def is_dst(timestamp):
    """Check if the given timestamp is in daylight savings time.
    
    Uses the config's DST settings. If not configured, defaults to US Eastern DST rules:
    - 2nd Sunday in March at 2:00 AM to 1st Sunday in November at 2:00 AM
    """
    try:
        dst_start = config.get('DST_Start', [3, 2, 6, 2])  # (month, week, weekday, hour)
        dst_end = config.get('DST_End', [11, 1, 6, 2])      # (month, week, weekday, hour)
    except:
        return False
    
    t = utime.localtime(timestamp)
    year, month, mday, hour, minute, second, wday, yday = t
    
    # Check if we're before DST starts or after DST ends
    if month < dst_start[0] or month > dst_end[0]:
        return month > dst_start[0] and month < dst_end[0]
    
    # Find the nth occurrence of weekday in the month
    def find_dst_switch_day(year, month, week_num, target_wday):
        """Find the date of the nth occurrence of weekday in given month.
        
        Args:
            year, month: Year and month (1-12)
            week_num: Which week (1=first, 2=second, etc; 6=last)
            target_wday: Target weekday (0=Monday, 6=Sunday in MicroPython)
        
        Returns:
            Day of month (1-31) for the target weekday in the given week
        """
        # Days in month (non-leap year)
        days_in_month = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        
        # Adjust for leap year
        if month == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
            max_day = 29
        else:
            max_day = days_in_month[month - 1]
        
        # Find first occurrence of target weekday in the month
        # Calculate what weekday day 1 is
        days_since_epoch = 0
        for y in range(1970, year):
            days_since_epoch += 366 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 365
        for m in range(1, month):
            if m == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
                days_since_epoch += 29
            else:
                days_since_epoch += days_in_month[m - 1]
        
        first_wday = (days_since_epoch + 3) % 7  # Jan 1, 1970 was Thursday (wday=3)
        
        # Find first occurrence of target weekday
        days_until_target = (target_wday - first_wday) % 7
        first_occurrence = 1 + days_until_target
        
        # For week_num=6, find the last occurrence (go forward and check if next would exceed month)
        if week_num == 6:
            candidate = first_occurrence + 4 * 7  # 5th occurrence
            if candidate <= max_day:
                return candidate
            else:
                return first_occurrence + 3 * 7  # Fall back to 4th
        
        # Calculate the week_num occurrence
        target_day = first_occurrence + (week_num - 1) * 7
        
        # Ensure it's within the month
        if target_day > max_day:
            target_day = max_day - ((max_day - target_day) % 7)
        
        return target_day
    
    if month == dst_start[0]:
        switch_day = find_dst_switch_day(year, month, dst_start[1], dst_start[2])
        if mday < switch_day:
            return False
        if mday > switch_day:
            return True
        # On switch day, check hour
        return hour >= dst_start[3]
    
    if month == dst_end[0]:
        switch_day = find_dst_switch_day(year, month, dst_end[1], dst_end[2])
        if mday < switch_day:
            return True
        if mday > switch_day:
            return False
        # On switch day, check hour
        return hour < dst_end[3]
    
    return True


def rtc_to_timecode(tz_offset_hours=None):
    global disp
    """Produce a :class:`pico_timecode.timecode` from the current RTC.

    ``tz_offset_hours`` is added to the UTC clock before the conversion to
    approximate a local time zone; the argument can be negative.  Frames
    are initialised to zero, so the first call to the engine will start at
    :samp:`hh:mm:ss:00`. Automatically applies daylight savings if configured.
    """
    if tz_offset_hours is None:
        tz_offset_hours = config.get('TZ_Offset', -5)
    
    # Apply daylight savings adjustment if applicable
    utc_timestamp = utime.time()
    local_timestamp = utc_timestamp + tz_offset_hours * 3600
    
    if is_dst(local_timestamp):
        dst_offset = config.get('DST_Offset', 1)  # Additional offset during DST (usually +1 hour)
        local_timestamp += dst_offset * 3600
    
    t = utime.localtime(local_timestamp)
  
    hh = t[3]
    mm = t[4]
    ss = t[5]
    ff = '00'
    # disp.from_ascii(f'{hh:02d}:{mm:02d}:{ss:02d}:00', True)
    pt.eng.tc.from_ascii(f'{hh:02d}:{mm:02d}:{ss:02d}:00', True)
    print(f'{hh:02d}:{mm:02d}:{ss:02d}')

def connect_wifi(ssid, password, timeout=15, retry_delay=10):
    """Activate station interface and connect to the given network.

    Keeps retrying until a connection is established. Each attempt waits up
    to ``timeout`` seconds, then pauses for ``retry_delay`` seconds before
    retrying.
    """
    print("WiFi connect called")
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    attempt = 1

    while True:
        if wlan.isconnected():
            print("Wi‑Fi configured –", wlan.ifconfig())
            return wlan

        print(f"Wi‑Fi connection attempt {attempt}")
        print(f"ssid = {ssid}, password = {password}")
        wlan.connect(ssid, password)
        start = utime.ticks_ms()
        while not wlan.isconnected():
            if utime.ticks_diff(utime.ticks_ms(), start) > timeout * 1000:
                print(f"Wi‑Fi connection attempt {attempt} timed out after {timeout}s")
                break
            utime.sleep(1)
            print('Waiting to connect')

        if wlan.isconnected():
            print("Wi‑Fi configured –", wlan.ifconfig())
            return wlan

        try:
            wlan.disconnect()
        except Exception:
            pass

        print(f"Retrying Wi‑Fi in {retry_delay} seconds...")
        utime.sleep(retry_delay)
        attempt += 1

def sync_ntp(host=config.get('NTP', "time.nist.gov")):
    """Fetch time from an NTP server and update the internal RTC.

    The ``ntptime`` module updates :mod:`utime`'s clock in UTC.  If a
    daylight‑saving or local offset is required it must be applied when
    converting to the :class:`pico_timecode.timecode` below.
    """
    try:
        ntptime.host = host
        ntptime.settime()
        print("RTC synced to NTP")
    except Exception as e:
        print("NTP sync failed:", e)

def start_state_machines(mode=pt.RUN):

    if pt.eng.is_running():
        pt.stop = True
        while pt.eng.is_running():
            sleep(0.1)

    # restart...
    # try:
    #     setting = config.setting['tc_start']
    #     if setting[2] == ":":
    #         pt.eng.tc.from_ascii(setting, True)
    #     else:
    #         pt.eng.tc.from_ascii(setting, False)
    # except:
    #     pt.eng.tc.from_ascii("00:00:00:00")

    # pt.eng.tc.from_ascii(rtc_to_timecode(), False)

    pt.eng.tc.set_fps_df(30, False)

    pt.eng.sm = []
    pt.eng.mode = mode

    sm_freq = int(pt.eng.tc.fps + 0.1) * 80 * 32
    if pt.eng.mode > pt.MONITOR:
        pt.eng.sm.append(rp2.StateMachine(pt.SM_START, pt.start_from_sync, freq=sm_freq,
                           in_base=Pin(21),
                           jmp_pin=Pin(21)))        # RX Decoding
    else:
        pt.eng.sm.append(rp2.StateMachine(pt.SM_START, pt.auto_start, freq=sm_freq,
                           jmp_pin=Pin(21)))

    # TX State Machines
    if pt._hasUsbDevice:
        pt.eng.sm.append(rp2.StateMachine(pt.SM_BLINK, pt.shift_led_irq_4x, freq=sm_freq,
                               jmp_pin=Pin(3),          # Qtr_Clk on GPIO3
                               out_base=Pin(2)))        # LED on GPIO2
    else:
        pt.eng.sm.append(rp2.StateMachine(pt.SM_BLINK, pt.shift_led_irq_1x, freq=sm_freq,
                               jmp_pin=Pin(3),          # Qtr_Clk on GPIO3
                               out_base=Pin(2)))        # LED on GPIO2

    pt.eng.sm.append(rp2.StateMachine(pt.SM_BUFFER, pt.buffer_out, freq=sm_freq,
                           out_base=Pin(22)))       # Output of 'raw' bitstream

    # always run differential outs (MIC level)
    # outs can be static, and not interfer with incoming/RX LTC for jam'ing
    # force pins 9 & 10 to mux to GPIO, muxing will be changed later
    mem32[IO_BANK0_BASE + 0x04c] = (mem32[IO_BANK0_BASE + 0x04c] & 0xFFFFFFE0) + 0x5
    mem32[IO_BANK0_BASE + 0x054] = (mem32[IO_BANK0_BASE + 0x054] & 0xFFFFFFE0) + 0x5

    pt.eng.sm.append(rp2.StateMachine(pt.SM_ENCODE, pt.encode_dmc2, freq=sm_freq,
                           jmp_pin=Pin(22),
                           in_base=Pin(9),         # same as pin as out
                           out_base=Pin(9)))       # Encoded LTC Output

    pt.eng.sm.append(rp2.StateMachine(pt.SM_TX_RAW, pt.tx_raw_value, freq=sm_freq))

    # RX State Machines
    pt.eng.sm.append(rp2.StateMachine(pt.SM_SYNC, pt.sync_and_read, freq=sm_freq,
                               jmp_pin=Pin(19),
                               in_base=Pin(19),
                               out_base=Pin(21),
                               set_base=Pin(21)))       # 'sync' from RX bitstream
    
    pt.eng.sm.append(rp2.StateMachine(pt.SM_DECODE, pt.decode_dmc, freq=sm_freq,
                               jmp_pin=Pin(11),         # LTC Input ...
                               in_base=Pin(11),         # ... from 'other' device
                               set_base=Pin(19)))       # Decoded LTC Input


    # # DEBUG: check the PIO code space/addresses
    # for base in [0x50200000, 0x50300000]:
    #     for offset in [0x0d4, 0x0ec, 0x104, 0x11c]:
    #         print("0x%8.8x : 0x%8.8x = 0x%8.8x" % (base + offset, mem32[base + offset], mem32[base + offset + 4]))
    

    # correct clock dividers
    pt.eng.config_clocks(pt.eng.tc.fps)

    # set up IRQ handler
    for m in pt.eng.sm:
        m.irq(handler=pt.irq_handler, hard=True)

    if pt._hasUsbDevice:
        # set up MTC engine
        pt.mtc = pt.MTC()
        pt.mtc.init()

    pt.stop = False
    _thread.start_new_thread(pt.pico_timecode_thread, (pt.eng, lambda: pt.stop))

def ltc_generate():

    # Set the CPU clock, for better computation of PIO freqs
    if machine.freq() != 180000000:
        machine.freq(180000000)

# load PIO blocks, and start pico_timecode thread
    pt.eng = pt.engine()
    rtc_to_timecode()
    start_state_machines(pt.eng.mode)

    while True:
        utime.sleep(300)
        sync_ntp()
        rtc_to_timecode()

if __name__ == "__main__":
    print("Pico_2_W_LTC...")
    print("Pico-Timecode " + pt.VERSION)
    print("www.github.com/mungewell/pico-timecode")
    connect_wifi(config.get('ssid', 'default_ssid'), config.get('pass', 'default_pass'))
    sync_ntp()

    ltc_generate()
