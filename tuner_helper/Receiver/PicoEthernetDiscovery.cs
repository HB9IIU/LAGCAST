using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;

namespace QocastPlayer.Receiver
{
    internal static class PicoEthernetDiscovery
    {
        internal static MiniTiounerDevice[] Discover(int timeoutMs = 2500)
        {
            var devices = new Dictionary<string, PicoEthernetProtocol.Discovery>(StringComparer.OrdinalIgnoreCase);
            try
            {
                using (var udp = new UdpClient())
                {
                    udp.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true);
                    udp.Client.Bind(new IPEndPoint(IPAddress.Any, 9997));
                    DateTime end = DateTime.UtcNow.AddMilliseconds(timeoutMs);
                    while (DateTime.UtcNow < end)
                    {
                        int remaining = Math.Max(1, (int)(end - DateTime.UtcNow).TotalMilliseconds);
                        udp.Client.ReceiveTimeout = remaining;
                        try
                        {
                            IPEndPoint sender = new IPEndPoint(IPAddress.Any, 0);
                            var found = PicoEthernetProtocol.ParseBroadcast(Encoding.ASCII.GetString(udp.Receive(ref sender)));
                            if (found != null && sender.Address.Equals(found.Address)) devices[found.Serial] = found;
                        }
                        catch (SocketException ex) when (ex.SocketErrorCode == SocketError.TimedOut) { break; }
                    }
                }
            }
            catch (Exception ex) { Serilog.Log.Warning(ex, "PicoTuner Ethernet discovery unavailable"); }
            return devices.Values.SelectMany(d => Enumerable.Range(1, 2).Select(channel => new MiniTiounerDevice("PICO-NET-" + d.Serial + "-" + channel, "PicoTuner Ethernet · CH " + channel)
            { NetworkAddress = d.Address.ToString(), NetworkBasePort = d.BasePort, NetworkChannel = channel, UsbDescription = d.Board })).ToArray();
        }
    }
}
