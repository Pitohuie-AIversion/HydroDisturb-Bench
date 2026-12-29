import java.io.File;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import com.comsol.model.util.ModelUtil;

/**
 * Single-process COMSOL 5.5 Java API launcher (Java 7 source syntax, JRE 8 runtime).
 *
 * COMSOL 5.5 does not bundle com.sun.jna; native DLL directories are configured in
 * PATH and -Djava.library.path by the Python launcher before JVM startup.
 */
public class ComsolStandalone55 {
    private static final Set<String> GRAPHICS_COMMANDS = Collections.unmodifiableSet(
        new HashSet<String>(Arrays.asList("export-image", "execute-java-graphics"))
    );

    private static String decode(String value) {
        return new String(Base64.getDecoder().decode(value), StandardCharsets.UTF_8);
    }

    public static void main(String[] args) {
        try {
            System.setOut(new PrintStream(System.out, true, "UTF-8"));
            System.setErr(new PrintStream(System.err, true, "UTF-8"));
            if (args == null || args.length == 0) {
                throw new IllegalArgumentException("Missing base64 root argument");
            }
            // args[0] is the COMSOL 5.5 root path (decoded for symmetry with 6.4 launcher)
            String root = decode(args[0]);
            if (root == null || root.isEmpty()) {
                throw new IllegalArgumentException("Empty COMSOL 5.5 root path");
            }

            String[] commands = new String[args.length - 1];
            for (int i = 1; i < args.length; i++) {
                commands[i - 1] = decode(args[i]);
            }

            boolean graphics = commands.length > 0 && GRAPHICS_COMMANDS.contains(commands[0]);
            String isolatedPreferences = System.getProperty("cs.prefsdir");
            if (graphics && (!"sw".equals(System.getProperty("cs.3drend"))
                    || isolatedPreferences == null || !new File(isolatedPreferences).isDirectory())) {
                throw new IllegalStateException(
                    "Image export requires pre-init software renderer and isolated preferences"
                );
            }

            ModelUtil.initStandalone(graphics);
            ModelUtil.showProgress((String) null);
            if (graphics) {
                // COMSOL 5.5 initStandalone(true) resets in-memory renderer prefs to "ogl"
                // even with -Dcs.3drend=sw; enforce software rendering explicitly before export.
                ModelUtil.setPreference("graphics.rendering.3drend", "sw");
                ModelUtil.setPreference("graphics.image.softwareimageexport", "on");
                String rendererPreference = "graphics.rendering.3drend";
                String actualRenderer = ModelUtil.getPreference(rendererPreference);
                if (!"sw".equals(actualRenderer)) {
                    throw new IllegalStateException(
                        "Software renderer preference readback failed: " + actualRenderer
                    );
                }
                System.out.println("COMSOL_GRAPHICS_RENDERER_READBACK=" + actualRenderer);
                System.out.println(
                    "COMSOL_GRAPHICS_PREFSDIR_READBACK="
                        + Base64.getEncoder().encodeToString(
                            isolatedPreferences.getBytes(StandardCharsets.UTF_8)
                        )
                );
            }
            ComsolBridge55.main(commands);
            ModelUtil.clear();
            System.exit(0);
        } catch (Throwable error) {
            error.printStackTrace();
            System.exit(1);
        }
    }
}
