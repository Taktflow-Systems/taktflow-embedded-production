# SPDX-License-Identifier: Apache-2.0
# Runs inside Renode (IronPython). Serves xil/engine/renode/link.py until "Q"; time only passes inside "R".
import os

import clr
clr.AddReference("System.Net.Sockets")

from System import Array, Byte  # noqa: E402
from System.IO import StreamReader, StreamWriter  # noqa: E402
from System.Net.Sockets import TcpClient  # noqa: E402
from Antmicro.Renode.Core import EmulationManager  # noqa: E402
from Antmicro.Renode.Core.CAN import CANMessageFrame  # noqa: E402
from Antmicro.Renode.Time import TimeInterval  # noqa: E402


def serve():
    emulation = EmulationManager.Instance.CurrentEmulation
    client = TcpClient("127.0.0.1", int(os.environ["XIL_RENODE_PORT"]))
    client.NoDelay = True
    reader = StreamReader(client.GetStream())
    writer = StreamWriter(client.GetStream())
    writer.NewLine = "\n"
    try:
        machines, sent = {}, {}

        def hook(name, machine):
            cpu = machine["sysbus.cpu"]

            def on_frame(frame):
                cpu.SyncTime()  # without it the clock is that of the last quantum, or not, by host scheduling
                t_us = int(round(machine.ElapsedVirtualTime.TimeElapsed.TotalSeconds * 1e6))
                data = "".join("%02X" % b for b in frame.Data) or "-"
                sent[name].append((t_us, int(frame.Id), data))

            machine["sysbus.fdcan1"].FrameSent += on_frame

        order = list(XIL_NODES)  # noqa: F821 - link.py sets it in the monitor
        for name in order:
            ok, machine = emulation.TryGetMachineByName(name)
            if not ok:
                raise Exception("no machine " + name)
            machines[name], sent[name] = machine, []
            hook(name, machine)
        now = 0
        while True:
            words = (reader.ReadLine() or "Q").split()
            if words[0] == "Q":
                return
            if words[0] == "R":
                emulation.RunFor(TimeInterval.FromMicroseconds(int(words[1])))
                now += int(words[1])
                for name in order:
                    for t_us, can_id, data in sent[name]:
                        writer.WriteLine("F %s %d %d %s" % (name, t_us, can_id, data))
                    del sent[name][:]
                writer.WriteLine("OK %d" % now)
                writer.Flush()
            elif words[0] == "S":
                can_id = int(words[2])
                text = "" if words[3] == "-" else words[3]
                data = Array[Byte]([int(text[i:i + 2], 16) for i in range(0, len(text), 2)])
                machines[words[1]]["sysbus.fdcan1"].OnFrameReceived(CANMessageFrame(can_id, data, can_id > 0x7FF))
            elif words[0] == "P":
                raw = machines[words[1]]["sysbus"].ReadBytes(int(words[2]), int(words[3]))
                writer.WriteLine("M " + "".join("%02X" % b for b in raw))
                writer.Flush()
    except Exception as exc:
        writer.WriteLine("ERR " + str(exc).replace("\n", " "))
        writer.Flush()
    finally:
        client.Close()


serve()
