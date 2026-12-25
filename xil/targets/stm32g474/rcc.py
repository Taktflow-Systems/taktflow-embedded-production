# SPDX-License-Identifier: Apache-2.0
# Stand-in for the G4 clock controller: every "on" bit reads back as "ready".
if request.IsInit:
    regs = {0x00: 0x500}
elif request.IsWrite:
    regs[request.Offset] = request.Value
elif request.IsRead:
    v = regs.get(request.Offset, 0)
    if request.Offset == 0x00:
        for on, rdy in ((8, 10), (16, 17), (24, 25)):
            v = (v & ~(1 << rdy)) | (((v >> on) & 1) << rdy)
    elif request.Offset == 0x08:
        v = (v & ~0xC) | ((v & 3) << 2)
    elif request.Offset in (0x90, 0x94, 0x98):
        v = (v & ~2) | ((v & 1) << 1)
    request.Value = v
