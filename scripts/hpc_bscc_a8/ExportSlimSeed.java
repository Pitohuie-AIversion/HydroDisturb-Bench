import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import com.comsol.model.*;
import com.comsol.model.util.*;

/**
 * Pure cross-platform COMSOL batch tool to extract ONLY the last frame of a transient
 * solution sequence (default: sol3) into a slim restart seed .mph (~0.3-0.5 GiB instead of ~35 GiB).
 * Also removes stale hdseed* solver sequences while preserving sol1 and sol2.
 *
 * Arguments (key=value only, never leading '-'):
 *   in=<source_checkpoint.mph>
 *   out=<slim_seed.mph>
 *   sol=<solution_tag>                  (default: sol3)
 *   expect_t=<double>                   (optional)
 *   expect_elems=<int>                  (default: 0; >0 enforces comp1/mesh1 element count)
 *   probe_json=<optional_path or none>  (default: none)
 */
public class ExportSlimSeed {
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

    private static String arraySample(double[] u, boolean tail) {
        int k = Math.min(5, u.length);
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < k; i++) {
            if (i > 0) sb.append(",");
            int idx = tail ? (u.length - k + i) : i;
            sb.append(String.format(Locale.ROOT, "%.17g", u[idx]));
        }
        sb.append("]");
        return sb.toString();
    }

    private static String fingerprintJson(double[] u) {
        if (u == null || u.length == 0) {
            throw new IllegalStateException("Solution vector is empty");
        }
        double sumSq = 0.0;
        double sum = 0.0;
        double min = Double.POSITIVE_INFINITY;
        double max = Double.NEGATIVE_INFINITY;
        for (double v : u) {
            if (!Double.isFinite(v)) {
                throw new IllegalStateException("Non-finite value detected in solution vector");
            }
            sumSq += v * v;
            sum += v;
            if (v < min) min = v;
            if (v > max) max = v;
        }
        double l2 = Math.sqrt(sumSq);
        return "{"
                + "\"len\":" + u.length
                + ",\"l2\":" + String.format(Locale.ROOT, "%.17g", l2)
                + ",\"min\":" + String.format(Locale.ROOT, "%.17g", min)
                + ",\"max\":" + String.format(Locale.ROOT, "%.17g", max)
                + ",\"sum\":" + String.format(Locale.ROOT, "%.17g", sum)
                + ",\"head5\":" + arraySample(u, false)
                + ",\"tail5\":" + arraySample(u, true)
                + "}";
    }

    private static double maxAbsDiff(double[] a, double[] b) {
        if (a.length != b.length) {
            throw new IllegalStateException("Vector length mismatch: " + a.length + " vs " + b.length);
        }
        double m = 0.0;
        for (int i = 0; i < a.length; i++) {
            double d = Math.abs(a[i] - b[i]);
            if (d > m) m = d;
        }
        return m;
    }

    private static void removeHdSeeds(Model model) {
        String[] tags = model.sol().tags();
        for (String tag : tags) {
            if (tag.startsWith("hdseed")) {
                model.sol().remove(tag);
                System.out.println("SLIM removed old seed tag=" + tag);
            }
        }
    }

    private static void slimToLastFrame(SolverSequence sol, double tLast, double[] uLast, double[] uDotLast) {
        sol.clearSolutionData();
        sol.setU(1, uLast);
        if (uDotLast != null) {
            sol.setUDot(1, uDotLast);
        }
        sol.setPVals(new double[]{tLast});
        sol.createSolution();
    }

    private static boolean samePath(String a, String b) {
        if (a.equals(b)) return true;
        try {
            return Paths.get(a).toAbsolutePath().normalize().equals(Paths.get(b).toAbsolutePath().normalize());
        } catch (SecurityException ex) {
            return a.replace('\\', '/').equalsIgnoreCase(b.replace('\\', '/'));
        }
    }

    public static void main(String[] args) throws Exception {
        long t0 = System.nanoTime();
        Map<String, String> cfg = parseArgs(args);
        String inPath = cfg.get("in");
        String outPath = cfg.get("out");
        if (inPath == null || inPath.isEmpty() || outPath == null || outPath.isEmpty()) {
            throw new IllegalArgumentException("Required arguments: in=<stage.mph> out=<slim_seed.mph>");
        }
        if (samePath(inPath, outPath)) {
            throw new IllegalArgumentException("Refusing to overwrite input checkpoint in-place: " + inPath);
        }

        String solTag = cfg.getOrDefault("sol", "sol3");
        int expectElems = Integer.parseInt(cfg.getOrDefault("expect_elems", "0"));
        boolean hasExpectT = cfg.containsKey("expect_t") && !cfg.get("expect_t").isEmpty();
        double expectT = hasExpectT ? Double.parseDouble(cfg.get("expect_t")) : 0.0;
        String probeJsonPath = cfg.getOrDefault("probe_json", "none");

        int cores = Runtime.getRuntime().availableProcessors();
        System.out.println("SLIM loading in=" + inPath + " sol=" + solTag + " cores=" + cores);
        Model model = ModelUtil.loadCopy("Model", inPath);

        if (expectElems > 0) {
            int elems = model.component("comp1").mesh("mesh1").getNumElem();
            if (elems != expectElems) {
                throw new IllegalStateException("Mesh element mismatch: expected " + expectElems + ", got " + elems);
            }
            System.out.println("SLIM verified meshElems=" + elems);
        }

        SolverSequence sol = model.sol(solTag);
        if (sol.isEmpty()) {
            throw new IllegalStateException("Solution sequence is empty: " + solTag);
        }

        double[] pvals = sol.getPVals();
        if (pvals == null || pvals.length < 1) {
            throw new IllegalStateException("No pvals in solution sequence: " + solTag);
        }
        int n = pvals.length;
        double tFirst = pvals[0];
        double tLast = pvals[n - 1];
        if (hasExpectT && Math.abs(tLast - expectT) > 1e-8) {
            throw new IllegalStateException("Last time mismatch: expected " + expectT + ", got " + tLast);
        }
        if (!sol.isRealU(n)) {
            throw new IllegalStateException("Complex-valued solution is not supported for slim seed export");
        }

        System.out.println("SLIM orig frames=" + n + " tFirst=" + tFirst + " tLast=" + tLast
                + " paramNames=" + Arrays.toString(sol.getParamNames())
                + " size=" + Arrays.toString(sol.getSize()));

        double[] uLast = sol.getU(n);
        String uFingerprint = fingerprintJson(uLast);

        double[] uDotLast = null;
        try {
            double[] candidate = sol.getUDot(n);
            if (candidate != null && candidate.length == uLast.length) {
                uDotLast = candidate;
            }
        } catch (Throwable ex) {
            System.out.println("SLIM note: getUDot(" + n + ") unavailable: " + ex.getMessage());
        }
        System.out.println("SLIM uLast.len=" + uLast.length + " hasUDot=" + (uDotLast != null));

        removeHdSeeds(model);
        slimToLastFrame(sol, tLast, uLast, uDotLast);

        double[] pAfter = sol.getPVals();
        if (pAfter == null || pAfter.length != 1 || Math.abs(pAfter[0] - tLast) > 1e-12) {
            throw new IllegalStateException("Post-slim pvals verification failed: " + Arrays.toString(pAfter));
        }
        double[] uAfter = sol.getU(1);
        double maxDiff = maxAbsDiff(uAfter, uLast);
        if (maxDiff != 0.0) {
            throw new IllegalStateException("Post-slim u vector mismatch: maxAbsDiff=" + maxDiff);
        }

        // Parent directory must be created by the caller (avoids Security Manager filepermission=limited failures).
        model.save(outPath);
        long outBytes = -1L;
        try {
            outBytes = Files.size(Paths.get(outPath));
        } catch (Throwable ignore) {
            outBytes = -1L;
        }
        double elapsedSec = (System.nanoTime() - t0) / 1e9;

        String json = "{"
                + "\"status\":\"SUCCESS\""
                + ",\"in\":" + jsonEscape(inPath)
                + ",\"out\":" + jsonEscape(outPath)
                + ",\"sol\":" + jsonEscape(solTag)
                + ",\"orig_frames\":" + n
                + ",\"orig_t_first\":" + String.format(Locale.ROOT, "%.17g", tFirst)
                + ",\"t_last\":" + String.format(Locale.ROOT, "%.17g", tLast)
                + ",\"has_udot\":" + (uDotLast != null)
                + ",\"u_fingerprint\":" + uFingerprint
                + ",\"max_abs_diff_after\":" + String.format(Locale.ROOT, "%.17g", maxDiff)
                + ",\"out_bytes\":" + outBytes
                + ",\"elapsed_sec\":" + String.format(Locale.ROOT, "%.3f", elapsedSec)
                + ",\"cores\":" + cores
                + "}";

        if (!"none".equalsIgnoreCase(probeJsonPath)) {
            try {
                Path pj = Paths.get(probeJsonPath);
                if (pj.getParent() != null) {
                    Files.createDirectories(pj.getParent());
                }
                Files.writeString(pj, json + "\n", StandardCharsets.UTF_8);
            } catch (SecurityException ex) {
                System.out.println("SLIM note: probe_json write blocked by COMSOL security preferences ("
                        + ex.getMessage() + "); parse <<<SLIM_JSON>>> from stdout.");
            }
        }
        System.out.println("<<<SLIM_JSON>>>" + json + "<<<END_SLIM_JSON>>>");
    }
}
