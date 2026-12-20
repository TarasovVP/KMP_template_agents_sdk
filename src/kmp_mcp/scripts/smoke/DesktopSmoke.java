import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.Arrays;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Predicate;
import java.util.stream.Collectors;

/**
 * The checks of desktop-smoke.sh, run as a single source file: java --class-path ... DesktopSmoke.java
 * Every public method of SystemInfo that takes no arguments and returns String is called and printed; it must not throw
 * and must not return an empty string. A few methods have checks of their own on top of that.
 */
public class DesktopSmoke {
    private static final String CLASS = "com.tarasovvp.kmptemplate.SystemInfo";
    private static int failures = 0;

    private record Check(Predicate<String> accepts, String expected) {}

    private static void broken(String message) {
        System.out.println("SMOKE FAIL (desktop): behaviour is broken, not the build: " + message);
        failures++;
    }

    public static void main(String[] args) {
        // What a method must return beyond "not empty"; these methods must also exist.
        Map<String, Check> specific = new LinkedHashMap<>();
        specific.put("getInfo", new Check(v -> v.contains("Hello from KMP module"), "the greeting"));
        specific.put("getDeviceModel", new Check(v -> v.startsWith("Desktop ("), "a value starting with \"Desktop (\""));
        specific.put("getOsVersion", new Check(v -> !v.isEmpty(), "a non-empty string"));

        Object info = null;
        List<Method> methods = null;
        try {
            Class<?> type = Class.forName(CLASS);
            info = type.getConstructor().newInstance();
            methods = Arrays.stream(type.getMethods())
                    .filter(m -> m.getParameterCount() == 0 && m.getReturnType() == String.class)
                    .filter(m -> m.getDeclaringClass() != Object.class)
                    .sorted(Comparator.comparing(Method::getName))
                    .collect(Collectors.toList());
        } catch (Throwable e) {
            broken("cannot create " + CLASS + ": " + (e.getCause() != null ? e.getCause() : e));
            System.exit(1);
        }

        for (String name : specific.keySet()) {
            if (methods.stream().noneMatch(m -> m.getName().equals(name))) {
                broken(name + "() is not a public String method of SystemInfo");
            }
        }
        for (Method method : methods) {
            String name = method.getName();
            String value;
            try {
                value = (String) method.invoke(info);
            } catch (InvocationTargetException e) {
                broken(name + "() threw: " + String.valueOf(e.getCause()).split("\n")[0]);
                continue;
            } catch (Throwable e) {
                broken(name + "() cannot be called: " + e);
                continue;
            }
            System.out.println(name + "() = " + value);
            Check check = specific.get(name);
            if (value == null) {
                broken(name + "() returned null");
            } else if (value.isEmpty()) {
                broken(name + "() returned an empty string");
            } else if (check != null && (!check.accepts().test(value))) {
                broken(name + "() returned \"" + value + "\", expected " + check.expected());
            }
        }
        if (failures > 0) {
            System.exit(1);
        }
        System.out.println("SMOKE OK (desktop)");
    }
}
