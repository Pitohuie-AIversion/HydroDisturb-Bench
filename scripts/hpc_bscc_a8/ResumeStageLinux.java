import java.math.BigDecimal;
import java.nio.file.*;
import java.util.*;
import com.comsol.model.*;
import com.comsol.model.util.*;

/**
 * Pure cross-platform COMSOL batch stage runner for BSCC-A8 (Linux) and local checks.
 * Preserves the exact solver settings from pulse_snippet in np92_restart195/job_worker.py:
 *   dt=0.025[s], maxsegiter=40, subjtech=onevery, maxlinit=100,
 *   maxcoarsedof=30000, consistent=off, tstepsbdf=manual.
 *
 * Works with BOTH 1-frame slim seeds and full 141-frame checkpoints.
 *
 * Arguments (key=value only, never leading '-'):
 *   in=<input.mph>
 *   out=<output_stage.mph>
 *   tstart=<double>
 *   tend=<double>
 *   dt=<double>                         (default: 0.025)
 *   dropseed=<true|false>               (default: true; removes hdseed before saving out)
 *   nextseed=<path or none>             (default: none; saves 1-frame slim seed after out)
 *   maxsteps=<int>                      (default: 0; >0 truncates tlist for continuity/speed test)
 *   expect_elems=<int>                  (default: 1488130; 0 to skip)
 *   sol=<sol_tag>                       (default: sol3)
 */
public class ResumeStageLinux {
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

    private static String formatDecimal(BigDecimal bd) {
        BigDecimal s = bd.stripTrailingZeros();
        if (s.compareTo(BigDecimal.ZERO) == 0) {
            return "0";
        }
        return s.toPlainString();
    }

    private static String fingerprintJson(double[] u) {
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
        return "{"
                + "\"len\":" + u.length
                + ",\"l2\":" + String.format(Locale.ROOT, "%.17g", Math.sqrt(sumSq))
                + ",\"min\":" + String.format(Locale.ROOT, "%.17g", min)
                + ",\"max\":" + String.format(Locale.ROOT, "%.17g", max)
                + ",\"sum\":" + String.format(Locale.ROOT, "%.17g", sum)
                + "}";
    }

    private static double[] diffStats(double[] a, double[] b) {
        if (a.length != b.length) {
            throw new IllegalStateException("Vector length mismatch: " + a.length + " vs " + b.length);
        }
        double maxAbs = 0.0;
        double diffSq = 0.0;
        double refSq = 0.0;
        for (int i = 0; i < a.length; i++) {
            double d = a[i] - b[i];
            double ad = Math.abs(d);
            if (ad > maxAbs) maxAbs = ad;
            diffSq += d * d;
            refSq += b[i] * b[i];
        }
        double relL2 = refSq > 0.0 ? Math.sqrt(diffSq / refSq) : Math.sqrt(diffSq);
        return new double[]{maxAbs, relL2};
    }

    private static void removeHdSeedsExcept(Model model, String keepTag) {
        String[] tags = model.sol().tags();
        for (String tag : tags) {
            if (tag.startsWith("hdseed") && (keepTag == null || !tag.equals(keepTag))) {
                model.sol().remove(tag);
                System.out.println("STAGE removed old seed tag=" + tag);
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
        long t0All = System.nanoTime();
        Map<String, String> cfg = parseArgs(args);

        String inPath = cfg.get("in");
        String outPath = cfg.get("out");
        String tStartStrIn = cfg.get("tstart");
        String tEndStrIn = cfg.get("tend");
        if (inPath == null || outPath == null || tStartStrIn == null || tEndStrIn == null) {
            throw new IllegalArgumentException(
                    "Required arguments: in=<in.mph> out=<out.mph> tstart=<double> tend=<double>");
        }
        if (samePath(inPath, outPath)) {
            throw new IllegalArgumentException("Refusing to overwrite input file in-place: " + inPath);
        }

        String dtStrIn = cfg.getOrDefault("dt", "0.025");
        boolean dropSeed = Boolean.parseBoolean(cfg.getOrDefault("dropseed", "true"));
        String nextSeedArg = cfg.getOrDefault("nextseed", "none");
        int maxSteps = Integer.parseInt(cfg.getOrDefault("maxsteps", "0"));
        int expectElems = Integer.parseInt(cfg.getOrDefault("expect_elems", "1488130"));
        String solTag = cfg.getOrDefault("sol", "sol3");

        BigDecimal bdStart = new BigDecimal(tStartStrIn.trim());
        BigDecimal bdEnd = new BigDecimal(tEndStrIn.trim());
        BigDecimal bdDt = new BigDecimal(dtStrIn.trim());
        if (bdDt.compareTo(BigDecimal.ZERO) <= 0) {
            throw new IllegalArgumentException("dt must be > 0, got " + dtStrIn);
        }
        BigDecimal span = bdEnd.subtract(bdStart);
        BigDecimal[] divRem = span.divideAndRemainder(bdDt);
        if (divRem[1].compareTo(BigDecimal.ZERO) != 0 || divRem[0].intValueExact() < 1) {
            throw new IllegalArgumentException(
                    "Span (tend - tstart) must be a positive exact multiple of dt: "
                            + tStartStrIn + " -> " + tEndStrIn + " dt=" + dtStrIn);
        }
        int totalSteps = divRem[0].intValueExact();
        int nSteps = maxSteps > 0 ? Math.min(totalSteps, maxSteps) : totalSteps;

        double[] requested = new double[nSteps + 1];
        StringBuilder tlistSb = new StringBuilder();
        for (int k = 0; k <= nSteps; k++) {
            BigDecimal tk = bdStart.add(bdDt.multiply(BigDecimal.valueOf(k)));
            requested[k] = tk.doubleValue();
            if (k > 0) tlistSb.append(' ');
            tlistSb.append(formatDecimal(tk));
        }
        String tStartStr = formatDecimal(bdStart);
        String dtStr = formatDecimal(bdDt);
        double tStart = bdStart.doubleValue();
        double tEndTarget = requested[nSteps];

        int cores = Runtime.getRuntime().availableProcessors();
        System.out.println("STAGE loading in=" + inPath + " sol=" + solTag
                + " range=[" + tStartStr + ", " + formatDecimal(BigDecimal.valueOf(tEndTarget)) + "]"
                + " dt=" + dtStr + " steps=" + nSteps + " dropseed=" + dropSeed
                + " nextseed=" + nextSeedArg + " cores=" + cores);

        long tLoad0 = System.nanoTime();
        Model model = ModelUtil.loadCopy("Model", inPath);
        double loadSec = (System.nanoTime() - tLoad0) / 1e9;

        if (expectElems > 0) {
            int elems = model.component("comp1").mesh("mesh1").getNumElem();
            if (elems != expectElems) {
                throw new IllegalStateException("Mesh element mismatch: expected " + expectElems + ", got " + elems);
            }
        }

        SolverSequence sol = model.sol(solTag);
        String variables = null;
        String step = null;
        for (String tag : sol.feature().tags()) {
            String type = sol.feature(tag).getType();
            if ("Variables".equals(type)) {
                if (variables != null) throw new IllegalArgumentException("Multiple Variables nodes on " + solTag);
                variables = tag;
            }
            if ("Time".equals(type) || "Stationary".equals(type)) {
                if (step != null || !"Time".equals(type)) {
                    throw new IllegalArgumentException("Expected exactly one Time step on " + solTag);
                }
                step = tag;
            }
            if ("Parametric".equals(type)) {
                throw new IllegalArgumentException("Segmented sweep unsupported");
            }
        }
        if (variables == null || step == null) {
            throw new IllegalArgumentException("Missing Variables or Time feature on " + solTag);
        }

        if (sol.isEmpty()) {
            throw new IllegalStateException("Empty checkpoint solution: " + solTag);
        }
        double[] hdSaved = sol.getPVals();
        if (hdSaved == null || hdSaved.length < 1) {
            throw new IllegalStateException("Checkpoint has no stored time frames");
        }
        double tSeedLast = hdSaved[hdSaved.length - 1];
        if (Math.abs(tSeedLast - tStart) > 1e-8) {
            throw new IllegalStateException("Seed last time mismatch: expected " + tStart + ", got " + tSeedLast);
        }
        double[] uSeedLast = sol.getU(hdSaved.length);
        String seedFpJson = fingerprintJson(uSeedLast);
        System.out.println("STAGE verified seed frames=" + hdSaved.length + " last_t=" + tSeedLast
                + " u_len=" + uSeedLast.length);

        String seed = "hdseed" + UUID.randomUUID().toString().replace("-", "");
        if (Arrays.asList(model.sol().tags()).contains(seed)) {
            throw new IllegalStateException("Checkpoint solution tag already in use: " + seed);
        }

        sol.copySolution(seed);
        sol.clearSolutionData();
        removeHdSeedsExcept(model, seed);

        SolverFeature vars = sol.feature(variables);
        SolverFeature node = sol.feature(step);
        vars.set("control", "user");
        vars.set("initmethod", "sol");
        vars.set("initsol", seed);
        vars.set("initsoluse", "current");
        vars.set("solnum", "last");
        vars.set("cname", new String[]{"t", "timestep"});
        vars.set("clist", new String[]{tStartStr, dtStr});

        node.set("control", "user");
        node.set("tlist", tlistSb.toString());

        SolverFeature grp = node.feature("se1");
        SolverFeature vp = grp.feature("ss1");
        SolverFeature lin = node.feature("i1");
        SolverFeature mg = lin.feature("mg1");
        if (!Arrays.asList(vp.getStringArray("segvar")).contains("comp1_p")
                || !"i1".equals(vp.getString("linsolver"))
                || !mg.isActive()) {
            throw new IllegalStateException("Unexpected u/p solver block structure");
        }
        grp.set("maxsegiter", "40");
        vp.set("subjtech", "onevery");
        lin.set("maxlinit", "100");
        mg.set("maxcoarsedof", "30000");
        node.set("consistent", "off");
        node.set("tstepsbdf", "manual");
        node.set("timestepbdf", dtStr + "[s]");

        if (!"last".equals(vars.getString("solnum")) || !seed.equals(vars.getString("initsol"))) {
            throw new IllegalStateException("Invalid initial solution configuration");
        }

        System.out.println("PULSE_LINUX dt=" + node.getString("timestepbdf")
                + " group=" + grp.getString("maxsegiter")
                + " jac=" + vp.getString("subjtech")
                + " lin=" + lin.getString("maxlinit")
                + " mg=" + mg.getString("maxcoarsedof")
                + " cores=" + cores);

        long tSolve0 = System.nanoTime();
        sol.runAll();
        double solveSec = (System.nanoTime() - tSolve0) / 1e9;

        if (sol.isEmpty()) {
            throw new IllegalStateException("No solution produced after sol.runAll()");
        }
        double[] saved = sol.getPVals();
        if (saved.length != requested.length) {
            throw new IllegalStateException("Unexpected output frame count: expected "
                    + requested.length + ", got " + saved.length);
        }
        for (int i = 0; i < saved.length; i++) {
            double tol = 1e-9 * Math.max(1.0, Math.abs(requested[i]));
            if (!Double.isFinite(saved[i]) || Math.abs(saved[i] - requested[i]) > tol) {
                throw new IllegalStateException("Unexpected timestamp at index " + i
                        + ": expected " + requested[i] + ", got " + saved[i]);
            }
        }

        double[] u1 = sol.getU(1);
        double[] startDiff = diffStats(u1, uSeedLast);
        double relL2Step1 = -1.0;
        if (saved.length >= 2) {
            double[] u2 = sol.getU(2);
            relL2Step1 = diffStats(u2, u1)[1];
        }
        double[] uEnd = sol.getU(saved.length);
        String endFpJson = fingerprintJson(uEnd);
        double[] uDotEnd = null;
        if (!"none".equalsIgnoreCase(nextSeedArg)) {
            try {
                double[] candidate = sol.getUDot(saved.length);
                if (candidate != null && candidate.length == uEnd.length) {
                    uDotEnd = candidate;
                }
            } catch (Throwable ignore) {
                uDotEnd = null;
            }
        }

        if (dropSeed) {
            model.sol().remove(seed);
            System.out.println("STAGE dropped temporary seed=" + seed);
        }

        // Parent directory must be created by the caller (avoids Security Manager filepermission=limited failures).
        long tSave0 = System.nanoTime();
        model.save(outPath);
        double saveSec = (System.nanoTime() - tSave0) / 1e9;
        long outBytes = -1L;
        try {
            outBytes = Files.size(Paths.get(outPath));
        } catch (Throwable ignore) {
            outBytes = -1L;
        }

        long nextSeedBytes = -1L;
        if (!"none".equalsIgnoreCase(nextSeedArg)) {
            if (samePath(nextSeedArg, outPath) || samePath(nextSeedArg, inPath)) {
                throw new IllegalArgumentException("nextseed must differ from in and out: " + nextSeedArg);
            }
            removeHdSeedsExcept(model, null);
            double tEndActual = saved[saved.length - 1];
            slimToLastFrame(sol, tEndActual, uEnd, uDotEnd);
            double[] pCheck = sol.getPVals();
            double[] uCheck = sol.getU(1);
            if (pCheck.length != 1 || Math.abs(pCheck[0] - tEndActual) > 1e-12
                    || diffStats(uCheck, uEnd)[0] != 0.0) {
                throw new IllegalStateException("nextseed post-slim verification failed");
            }
            model.save(nextSeedArg);
            try {
                nextSeedBytes = Files.size(Paths.get(nextSeedArg));
            } catch (Throwable ignore) {
                nextSeedBytes = -1L;
            }
            System.out.println("STAGE saved slim nextseed=" + nextSeedArg + " bytes=" + nextSeedBytes);
        }

        double totalSec = (System.nanoTime() - t0All) / 1e9;
        String json = "{"
                + "\"status\":\"SUCCESS\""
                + ",\"in\":" + jsonEscape(inPath)
                + ",\"out\":" + jsonEscape(outPath)
                + ",\"tstart\":" + String.format(Locale.ROOT, "%.17g", requested[0])
                + ",\"tend\":" + String.format(Locale.ROOT, "%.17g", requested[requested.length - 1])
                + ",\"dt\":" + String.format(Locale.ROOT, "%.17g", bdDt.doubleValue())
                + ",\"frames\":" + saved.length
                + ",\"cores\":" + cores
                + ",\"load_sec\":" + String.format(Locale.ROOT, "%.3f", loadSec)
                + ",\"solve_sec\":" + String.format(Locale.ROOT, "%.3f", solveSec)
                + ",\"save_sec\":" + String.format(Locale.ROOT, "%.3f", saveSec)
                + ",\"total_sec\":" + String.format(Locale.ROOT, "%.3f", totalSec)
                + ",\"out_bytes\":" + outBytes
                + ",\"nextseed_bytes\":" + nextSeedBytes
                + ",\"dropseed\":" + dropSeed
                + ",\"seed_u_fp\":" + seedFpJson
                + ",\"end_u_fp\":" + endFpJson
                + ",\"start_max_abs_diff\":" + String.format(Locale.ROOT, "%.17g", startDiff[0])
                + ",\"start_rel_l2_diff\":" + String.format(Locale.ROOT, "%.17g", startDiff[1])
                + ",\"step1_rel_l2_diff\":" + String.format(Locale.ROOT, "%.17g", relL2Step1)
                + "}";
        System.out.println("<<<STAGE_JSON>>>" + json + "<<<END_STAGE_JSON>>>");
    }
}
