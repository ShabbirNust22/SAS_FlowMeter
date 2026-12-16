"""Find the flow register when the manual's map is unclear.

  python scan_registers.py COM5 --baud 9600 --slave 1 --start 0 --end 60

Prints every register as raw uint16 plus float32 interpretations of each word
pair (both word orders). Compare with the number shown on the meter's display.
"""
import argparse
import struct

import modbus_reader as mr

ap = argparse.ArgumentParser()
ap.add_argument("port")
ap.add_argument("--baud", type=int, default=9600)
ap.add_argument("--parity", default="N")
ap.add_argument("--slave", type=int, default=1)
ap.add_argument("--start", type=int, default=0)
ap.add_argument("--end", type=int, default=40)
ap.add_argument("--function", type=int, default=3, choices=[3, 4])
a = ap.parse_args()

c = mr._client(a.port, a.baud, a.parity, 1, 8, 1.0)
assert c.connect(), f"cannot open {a.port}"
print("addr  uint16   float32(AB CD)   float32(CD AB)")
for addr in range(a.start, a.end):
    rr = mr._read(c, a.function, addr, 2, a.slave)
    if rr.isError():
        print(f"{addr:4d}  (no response / illegal address)")
        continue
    hi, lo = rr.registers
    f1 = struct.unpack(">f", struct.pack(">HH", hi, lo))[0]
    f2 = struct.unpack(">f", struct.pack(">HH", lo, hi))[0]
    print(f"{addr:4d}  {hi:6d}   {f1:14.4f}   {f2:14.4f}")
c.close()
