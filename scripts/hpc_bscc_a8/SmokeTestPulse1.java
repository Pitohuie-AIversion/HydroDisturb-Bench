import java.util.*;
import com.comsol.model.*;
import com.comsol.model.util.*;

/**
 * Pure cross-platform COMSOL batch smoke test for pulse1.mph.
 * Verifies model loading, mesh element count, license checkout (CFD/HEATTRANSFER),
 * wall-distance solve (sol1 st1..su1), and a short segregated SST iteration benchmark (sol1 st2..s2).
 *
 * Arguments (key=value only, never leading '-'):
 *   in=<path/to/pulse1.mph>
 *   out=<optional/output.mph or none>   (default: none)
 *   segiter=<int>                       (default: 5)
 *   expect_elems=<int>                  (default: 1488130; 0 to skip)
 */
public class SmokeTestPulse1 {
    private static Map<String, String> parseArgs(String[] args) {
        Map<String, String> m = new LinkedHashMap<>();
        for (String a : args) {
            int eq = a.indexOf('=');
            if (eq <= 0) {
                throw new IllegalArgumentException("Expected key=value argument, got: " + a);
            }
            m.put(a.substring(0, eq).trim().toLowerCase(Locale.ROOT), a.substring(eq + 1));
        }
        return m;
    }

    private static String jsonEscape(String s) {
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\') sb.append("\\\\");
            else if (c == '"') sb.append("\\\"");
            else if (c == '\n') sb.append("\\n");
            else if (c == '\r') sb.append("\\r");
            else if (c == '\t') sb.append("\\t");
            else if (c < 32) sb.append(String.format("\\u%04x", (int) c));
            else sb.append(c);
        }
        sb.append("\"");
        return sb.toString();
    }

    private static String safeProp(String key) {
        try {
            return System.getProperty(key, "unknown");
        } catch (SecurityException ex) {
            return "restricted";
        }
    }

    private static String fmt(double v) {
        return String.format(Locale.ROOT, "%.3f", v);
    }

    public static void main(String[] args) throws Exception {
        long t0All = System.nanoTime();
        Map<String, String> cfg = parseArgs(args);
        String inPath = cfg.get("in");
        if (inPath == null || inPath.isEmpty()) {
            throw new IllegalArgumentException("Missing required argument: in=<pulse1.mph>");
        }
        String outPath = cfg.getOrDefault("out", "none");
        int segIter = Integer.parseInt(cfg.getOrDefault("segiter", "5"));
        int expectElems = Integer.parseInt(cfg.getOrDefault("expect_elems", "1488130"));
        if (segIter < 1) {
            throw new IllegalArgumentException("segiter must be >= 1, got " + segIter);
        }

        int cores = Runtime.getRuntime().availableProcessors();
        String osName = safeProp("os.name");
        String osArch = safeProp("os.arch");
        String javaVer = safeProp("java.version");
        System.out.println("SMOKE env os=" + osName
                + " arch=" + osArch
                + " java=" + javaVer
                + " cores=" + cores);
        System.out.println("SMOKE loading in=" + inPath);

        long tLoad0 = System.nanoTime();
        Model model = ModelUtil.loadCopy("Model", inPath);
        double loadSec = (System.nanoTime() - tLoad0) / 1e9;

        int meshElems = model.component("comp1").mesh("mesh1").getNumElem();
        String[] solTags = model.sol().tags();
        String[] studyTags = model.study().tags();
        System.out.println("SMOKE loaded in " + fmt(loadSec) + " s"
                + " meshElems=" + meshElems
                + " solTags=" + Arrays.toString(solTags)
                + " studyTags=" + Arrays.toString(studyTags));

        if (expectElems > 0 && meshElems != expectElems) {
            throw new IllegalStateException("Mesh element mismatch: expected "
                    + expectElems + ", got " + meshElems);
        }

        SolverSequence sol1 = model.sol("sol1");
        System.out.println("SMOKE running sol1 st1..su1 (wall distance + store sol2)...");
        long tS1 = System.nanoTime();
        sol1.runFromTo("st1", "su1");
        double s1Sec = (System.nanoTime() - tS1) / 1e9;
        System.out.println("SMOKE s1 (st1..su1) completed in " + fmt(s1Sec) + " s");

        SolverFeature s2 = sol1.feature("s2");
        SolverFeature se1 = s2.feature("se1");
        if (!"Segregated".equals(se1.getType())) {
            throw new IllegalStateException("Expected sol1/s2/se1 to be Segregated, got " + se1.getType());
        }
        se1.set("segterm", "iter");
        se1.set("segiter", String.valueOf(segIter));

        System.out.println("SMOKE running sol1 from st2 with segiter=" + segIter + "...");
        long tS2 = System.nanoTime();
        sol1.runFrom("st2");
        double s2Sec = (System.nanoTime() - tS2) / 1e9;
        double s2PerIter = s2Sec / segIter;
        System.out.println("SMOKE s2 (st2..end, segiter=" + segIter + ") completed in "
                + fmt(s2Sec) + " s (" + fmt(s2PerIter) + " s/iter)");

        if (!"none".equalsIgnoreCase(outPath)) {
            model.save(outPath);
            System.out.println("SMOKE saved out=" + outPath);
        }

        double totalSec = (System.nanoTime() - t0All) / 1e9;
        String json = "{"
                + "\"status\":\"SUCCESS\""
                + ",\"os\":" + jsonEscape(osName)
                + ",\"arch\":" + jsonEscape(osArch)
                + ",\"java\":" + jsonEscape(javaVer)
                + ",\"cores\":" + cores
                + ",\"mesh_elems\":" + meshElems
                + ",\"load_sec\":" + fmt(loadSec)
                + ",\"s1_sec\":" + fmt(s1Sec)
                + ",\"s2_sec\":" + fmt(s2Sec)
                + ",\"segiter\":" + segIter
                + ",\"s2_sec_per_iter\":" + fmt(s2PerIter)
                + ",\"total_sec\":" + fmt(totalSec)
                + "}";
        System.out.println("<<<SMOKE_JSON>>>" + json + "<<<END_SMOKE_JSON>>>");
    }
}
