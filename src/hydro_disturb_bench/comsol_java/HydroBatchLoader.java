import java.io.File;
import java.net.URL;
import java.net.URLClassLoader;

/** Register the vendor DLL directories before either Windows batch JVM starts COMSOL. */
public final class HydroBatchLoader extends ClassLoader {
    public HydroBatchLoader(ClassLoader parent) throws Exception {
        super(parent);
        File root = new File(System.getenv("HYDRO_BATCH_ROOT"));
        File jna = new File(System.getenv("HYDRO_BATCH_JNA"));
        File helper = new File(System.getenv("HYDRO_BATCH_HELPER"));
        // Keep this JNA instance out of the COMSOL plug-in class path.
        URL[] urls = {helper.toURI().toURL(), jna.toURI().toURL()};
        try (URLClassLoader loader = new URLClassLoader(urls, getPlatformClassLoader())) {
            loader.loadClass("HydroBatchLoader$Directories").getMethod("add", File.class)
                  .invoke(null, root);
        }
        System.err.println("HYDRO_BATCH_DLL_DIRS_OK=" + ProcessHandle.current().pid());
    }

    public static final class Directories {
        public static void add(File root) {
            com.sun.jna.NativeLibrary kernel = com.sun.jna.NativeLibrary.getInstance("kernel32");
            com.sun.jna.Function add = kernel.getFunction("AddDllDirectory");
            for (String sub : new String[]{"bin/win64", "lib/win64", "java/win64/jre/bin",
                    "ext/cadimport/win64", "ext/dcm/win64", "ext/dnn/win64",
                    "ext/cuda/win64", "ext/cudss/win64"}) {
                File dir = new File(root, sub);
                if (sub.startsWith("ext/") && !dir.isDirectory()) continue;
                if (add.invoke(com.sun.jna.Pointer.class, new Object[]{new com.sun.jna.WString(dir.getAbsolutePath())}) == null)
                    throw new IllegalStateException("AddDllDirectory failed: " + sub);
            }
            if (kernel.getFunction("SetDefaultDllDirectories").invokeInt(new Object[]{0x1000}) == 0)
                throw new IllegalStateException("SetDefaultDllDirectories failed");
        }
    }
}
