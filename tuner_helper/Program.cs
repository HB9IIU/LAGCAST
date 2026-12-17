// TunerHelper: called by latency_lab.py.
//   TunerHelper list
//       prints the connected tuners as JSON
//   TunerHelper tune <id> <rf_khz> <lnb_khz> <symbol_rate_ks> <udp_port>
//       tunes that tuner, sends the transport stream to udp://127.0.0.1:<udp_port> and prints one JSON
//       status line twice a second. Stops and releases the tuner when its standard input is closed.
//       LNB power always stays off.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Threading;
using Newtonsoft.Json;

namespace QocastPlayer.Receiver
{
    internal static class Program
    {
        private static int Main(string[] args)
        {
            if (args.Length == 1 && args[0] == "list") return List();
            if (args.Length == 6 && args[0] == "tune") return Tune(args);
            if (args.Length == 8 && args[0] == "scan") return Scan(args);
            Console.Error.WriteLine("usage: TunerHelper list | tune <id> <rf_khz> <lnb_khz> <symbol_rate_ks> <udp_port> | scan <id> <lnb_khz> <symbol_rate_ks> <low_khz> <high_khz> <step_khz> <try_first_khz or 0>");
            return 2;
        }

        // Steps one tuner through low..high (RF kHz) until it gets a lock that holds.
        // Prints {"state":"scanning",...} per step, and "found" at the end. Sweeps until found or stopped. Releases the tuner before exiting.
        private static int Scan(string[] args)
        {
            string id = args[1];
            long lnb = long.Parse(args[2], CultureInfo.InvariantCulture);
            long sr = long.Parse(args[3], CultureInfo.InvariantCulture);
            long low = long.Parse(args[4], CultureInfo.InvariantCulture);
            long high = long.Parse(args[5], CultureInfo.InvariantCulture);
            long step = Math.Max(10, long.Parse(args[6], CultureInfo.InvariantCulture));
            long first = long.Parse(args[7], CultureInfo.InvariantCulture);

            var quit = new ManualResetEvent(false);
            WatchForStop(quit);

            MiniTiounerDevice device;
            try { device = Find(id); }
            catch (Exception ex) { Say(new { state = "error", message = ex.Message }); return 1; }
            if (device == null) { Say(new { state = "error", message = "Tuner not found. Is another program using it?" }); return 1; }

            var frequencies = new List<long>();
            if (first > 0) frequencies.Add(first);
            for (long f = low; f <= high; f += step) if (f != first) frequencies.Add(f);

            var service = new ReceiverService(new PlayerConfig(), device.Serial, device.PicoTuner, device.PicoKey, device.PrimarySerial, device.SecondStreamSerial, device.BoardChannel, device.NetworkAddress, device.NetworkBasePort, device.NetworkChannel);
            service.Start();
            try
            {
                for (int waited = 0; !service.Connected; waited += 100)
                {
                    if (waited > 10000) { Say(new { state = "error", message = "Tuner not answering" }); return 1; }
                    if (quit.WaitOne(100)) return 0;
                }
                if (quit.WaitOne(300)) return 0;

                // sweep again and again until something locks or the app says stop
                for (int n = 0; ; n++)
                {
                    int i = n % frequencies.Count;
                    long rf = frequencies[i];
                    Say(new { state = "scanning", khz = rf, step = i + 1, steps = frequencies.Count });
                    service.Tune(rf - lnb, sr, true);
                    int held = 0;
                    for (int t = 0; t < 1500 || (held > 0 && t < 3000); t += 100)
                    {
                        if (quit.WaitOne(100)) return 0;
                        held = service.State == ReceiverState.Locked ? held + 100 : 0;
                        if (held >= 600)
                        {
                            // the demodulator can lock from the side; its carrier offset gives the real frequency
                            var status = service.LastStatus;
                            long offset = status == null ? 0 : (long)Math.Round(status.T1P2_frequency_carrier_offset / 1000.0);
                            Say(new { state = "found", khz = rf + offset });
                            return 0;
                        }
                    }
                }
            }
            finally
            {
                service.Park();
                service.Dispose();
            }
        }

        private static int List()
        {
            var found = new List<MiniTiounerDevice>();
            var errors = new List<string>();
            try { found.AddRange(MiniTiounerDiscovery.Discover()); }
            catch (Exception ex) { errors.Add("MiniTiouner search: " + ex.Message); }
            found.AddRange(PicoTunerDiscovery.Discover());
            found.AddRange(PicoEthernetDiscovery.Discover());

            Console.WriteLine(JsonConvert.SerializeObject(new
            {
                tuners = found.Select(t => new { id = t.Serial, name = t.Name, usb = t.UsbDescription, address = t.NetworkAddress }),
                errors
            }, Formatting.Indented));
            return 0;
        }

        private static void Say(object message)
        {
            Console.WriteLine(JsonConvert.SerializeObject(message));
            Console.Out.Flush();
        }

        // Stop when standard input closes, or when the file named in LATENCY_LAB_STOP_FILE appears
        // (the app uses the file: with Qt on Windows, closing stdin arrives seconds late).
        private static void WatchForStop(ManualResetEvent quit)
        {
            new Thread(() => { Console.In.ReadLine(); quit.Set(); }) { IsBackground = true }.Start();
            // never outlive the app: a helper left behind keeps the tuner locked
            int parent;
            if (Int32.TryParse(Environment.GetEnvironmentVariable("LATENCY_LAB_PARENT_PID"), out parent))
                new Thread(() =>
                {
                    try { System.Diagnostics.Process.GetProcessById(parent).WaitForExit(); }
                    catch (ArgumentException) { }
                    quit.Set();
                    Thread.Sleep(5000);
                    Environment.Exit(2);
                }) { IsBackground = true }.Start();

            string file = Environment.GetEnvironmentVariable("LATENCY_LAB_STOP_FILE");
            if (String.IsNullOrEmpty(file)) return;
            new Thread(() => { while (!System.IO.File.Exists(file)) Thread.Sleep(100); quit.Set(); }) { IsBackground = true }.Start();
        }

        private static MiniTiounerDevice Find(string id)
        {
            MiniTiounerDevice[] devices;
            if (id.StartsWith("PICO-NET-")) devices = PicoEthernetDiscovery.Discover();
            else if (id.StartsWith("PICO-")) devices = PicoTunerDiscovery.Discover();
            else devices = MiniTiounerDiscovery.Discover().ToArray();
            return devices.FirstOrDefault(d => d.Serial == id);
        }

        private static int Tune(string[] args)
        {
            string id = args[1];
            long rf = long.Parse(args[2], CultureInfo.InvariantCulture);
            long lnb = long.Parse(args[3], CultureInfo.InvariantCulture);
            long sr = long.Parse(args[4], CultureInfo.InvariantCulture);
            var target = new IPEndPoint(IPAddress.Loopback, int.Parse(args[5], CultureInfo.InvariantCulture));

            var quit = new ManualResetEvent(false);
            WatchForStop(quit);

            MiniTiounerDevice device;
            try { device = Find(id); }
            catch (Exception ex) { Say(new { state = "error", message = ex.Message }); return 1; }
            if (device == null) { Say(new { state = "error", message = "Tuner not found. Is another program using it?" }); return 1; }

            var service = new ReceiverService(new PlayerConfig(), device.Serial, device.PicoTuner, device.PicoKey, device.PrimarySerial, device.SecondStreamSerial, device.BoardChannel, device.NetworkAddress, device.NetworkBasePort, device.NetworkChannel);
            long ifKhz = rf - lnb;
            string problem = service.CheckTune(ifKhz, sr, true);
            if (problem != null) { Say(new { state = "error", message = problem }); return 1; }

            // whole transport packets, 7 per datagram, sent as soon as they are complete
            const int Packet = 188, Datagram = 188 * 7;
            var buffer = new List<byte>(Datagram * 8);
            var udp = new UdpClient();
            bool synced = false;
            service.TsTap = (data, count) =>
            {
                lock (buffer)
                {
                    if (count <= 0) { buffer.Clear(); synced = false; return; }
                    for (int i = 0; i < count; i++) buffer.Add(data[i]);
                    if (!synced)
                    {
                        int start = -1;
                        for (int i = 0; i + Packet < buffer.Count; i++)
                            if (buffer[i] == 0x47 && buffer[i + Packet] == 0x47) { start = i; break; }
                        if (start < 0) { if (buffer.Count > Packet * 4) buffer.RemoveRange(0, buffer.Count - Packet); return; }
                        buffer.RemoveRange(0, start);
                        synced = true;
                    }
                    while (buffer.Count >= Datagram)
                    {
                        byte[] d = buffer.GetRange(0, Datagram).ToArray();
                        udp.Send(d, d.Length, target);
                        buffer.RemoveRange(0, Datagram);
                    }
                }
            };

            service.Start();
            // direct: the frequency given here is the tuner's own (LNB already taken off), and LNB power is off
            service.Tune(ifKhz, sr, true);

            while (!quit.WaitOne(500))
            {
                var status = service.LastStatus;
                var station = service.Service;
                bool locked = service.State == ReceiverState.Locked;
                Say(new
                {
                    state = service.State.ToString().ToLowerInvariant(),
                    station = station == null ? null : station.ServiceName,
                    mer = locked && status != null ? (double?)(status.T1P2_mer / 10.0) : null
                });
            }

            service.Park();
            service.Dispose();
            udp.Close();
            return 0;
        }
    }
}
