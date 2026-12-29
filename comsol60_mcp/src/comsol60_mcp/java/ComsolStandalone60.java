import java.io.File;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import com.sun.jna.Function;
import com.sun.jna.NativeLibrary;
import com.sun.jna.Pointer;
import com.sun.jna.WString;
import com.comsol.model.util.ModelUtil;

/**
 * Single-process COMSOL 6.0 Java API launcher (OpenJDK 11 runtime).
 *
 * Uses com.sun.jna kernel32 AddDllDirectory + SetDefaultDllDirectories(0x1000)
 * for native Windows DLL resolution alongside PATH / -Djava.library.path,
 * and enforces graphics.rendering.3drend=sw after ModelUtil.initStandalone(true).
 */
public class ComsolStandalone60 {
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
            String root = decode(args[0]);
            if (root == null || root.isEmpty()) {
                throw new IllegalArgumentException("Empty COMSOL 6.0 root path");
            }

            if (System.getProperty("os.name", "").toLowerCase().contains("win")) {
                NativeLibrary kernel = NativeLibrary.getInstance("kernel32");
                Function add = kernel.getFunction("AddDllDirectory");
                for (String sub : new String[]{
                        "bin/win64",
                        "lib/win64",
                        "java/win64/jre/bin",
                        "ext/cadimport/win64",
                        "ext/dcm/win64",
                        "ext/graphicsmagick/win64",
                        "ext/sqlite/win64"}) {
                    if (sub.startsWith("ext/") && !new File(root, sub).isDirectory()) {
                        continue;
                    }
                    if (add.invoke(Pointer.class, new Object[]{new WString(root + "/" + sub)}) == null) {
                        throw new IllegalStateException("AddDllDirectory failed: " + sub);
                    }
                }
                if (kernel.getFunction("SetDefaultDllDirectories").invokeInt(new Object[]{Integer.valueOf(0x1000)}) == 0) {
                    throw new IllegalStateException("SetDefaultDllDirectories failed");
                }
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
                // COMSOL 6.0 initStandalone(true) resets graphics.rendering.3drend to "ogl"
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
            ComsolBridge60.main(commands);
            ModelUtil.clear();
            System.exit(0);
        } catch (Throwable error) {
            error.printStackTrace();
            System.exit(1);
        }
    }
}
