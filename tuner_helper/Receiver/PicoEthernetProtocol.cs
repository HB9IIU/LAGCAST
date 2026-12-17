using System;
using System.Collections.Generic;
using System.Globalization;
using System.Net;
using System.Text;

namespace QocastPlayer.Receiver
{
    // Wire formats used by PicoTuneWH/WinterHill firmware. No commands are sent by discovery.
    internal static class PicoEthernetProtocol
    {
        internal sealed class Discovery
        {
            public string Serial, Board, Firmware;
            public IPAddress Address;
            public int BasePort;
        }
        internal static Discovery ParseBroadcast(string text)
        {
            if (String.IsNullOrEmpty(text) || text.IndexOf("PicoTuner Broadcast", StringComparison.OrdinalIgnoreCase) < 0) return null;
            var values = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (string line in text.Split('\n'))
            {
                string v = line.Trim();
                foreach (string key in new[] { "Pico Serial", "IP Address", "Board type", "Software", "Mode", "Base IP Port" })
                    if (v.StartsWith(key + " ", StringComparison.OrdinalIgnoreCase)) values[key] = v.Substring(key.Length).Trim();
            }
            string serial, ip, mode, port; IPAddress address; int basePort;
            if (!values.TryGetValue("Pico Serial", out serial) || serial.Length == 0 ||
                !values.TryGetValue("IP Address", out ip) || !IPAddress.TryParse(ip, out address) || address.Equals(IPAddress.Any) ||
                !values.TryGetValue("Mode", out mode) || !mode.Equals("WinterHill", StringComparison.OrdinalIgnoreCase) ||
                !values.TryGetValue("Base IP Port", out port) || !Int32.TryParse(port, out basePort) || basePort < 1 || basePort > 65490) return null;
            string board, firmware; values.TryGetValue("Board type", out board); values.TryGetValue("Software", out firmware);
            return new Discovery { Serial = serial, Address = address, BasePort = basePort, Board = board, Firmware = firmware };
        }
        internal static string TuneCommand(int basePort, int channel, long rfKhz, long offsetKhz, uint symbolRateKsps)
        {
            if (channel < 1 || channel > 2 || basePort < 1 || basePort > 65490 || rfKhz <= 0 || offsetKhz < 0 || symbolRateKsps == 0) throw new ArgumentOutOfRangeException();
            return String.Format(CultureInfo.InvariantCulture, "[to@wh] rcv={0},freq={1},offset={2},srate={3},fplug=A\n", basePort % 100 + channel, rfKhz, offsetKhz, symbolRateKsps);
        }
    }
}
