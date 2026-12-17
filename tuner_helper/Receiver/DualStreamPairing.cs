using System;
using System.Collections.Generic;
using System.Linq;

namespace QocastPlayer.Receiver
{
    // USB serials on the primary and second-stream FTDI chips need not match. Only infer a
    // pairing when exactly one compatible board and one matching second-stream port exist.
    internal static class DualStreamPairing
    {
        internal static Dictionary<string, string> Unambiguous(IEnumerable<string> boards, IEnumerable<string> streams)
        {
            string[] primary = boards.Where(x => !String.IsNullOrWhiteSpace(x)).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            string[] secondary = streams.Where(x => !String.IsNullOrWhiteSpace(x)).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (primary.Length == 1 && secondary.Length == 1) result.Add(primary[0], secondary[0]);
            return result;
        }
    }
}
