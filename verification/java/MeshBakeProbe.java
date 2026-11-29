import com.example.taczmeshloader.core.PolyMesh;
import com.google.gson.*;
import java.io.Reader;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;

/** Calls the unchanged TML constructor and reads its CPU arrays; never uploads or renders. */
public final class MeshBakeProbe {
    private static float[] floats(PolyMesh mesh, String name) throws Exception {
        Field field = PolyMesh.class.getDeclaredField(name);
        field.setAccessible(true);
        return (float[]) field.get(mesh);
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("Usage: MeshBakeProbe INPUT.geo.json (JSON result on stdout)");
        }
        JsonObject raw;
        try (Reader reader = Files.newBufferedReader(Path.of(args[0]), StandardCharsets.UTF_8)) {
            raw = JsonParser.parseReader(reader).getAsJsonObject();
        }
        JsonObject result = new JsonObject();
        result.addProperty("probe", "TML 0.1.8 PolyMesh constructor CPU arrays");
        result.addProperty("meshClassLocation", PolyMesh.class.getProtectionDomain().getCodeSource().getLocation().toString());
        result.addProperty("geometryIndex", 0);
        result.addProperty("space", "bone-local block units; before bone/animation/render transforms");
        result.addProperty("normalConvention", "stored baked normal, used by VBO; compileConsumer negates XYZ before pose.normal()");
        JsonArray outputBones = new JsonArray();
        result.add("bones", outputBones);
        JsonArray geometries = raw.has("minecraft:geometry") ? raw.getAsJsonArray("minecraft:geometry") : null;
        if (geometries != null && !geometries.isEmpty()) {
            JsonObject geo = geometries.get(0).getAsJsonObject();
            float width = geo.getAsJsonObject("description").get("texture_width").getAsFloat();
            float height = geo.getAsJsonObject("description").get("texture_height").getAsFloat();
            result.addProperty("textureWidth", width);
            result.addProperty("textureHeight", height);
            JsonArray bones = geo.getAsJsonArray("bones");
            if (bones != null) {
                for (JsonElement element : bones) {
                    JsonObject bone = element.getAsJsonObject();
                    if (!bone.has("poly_mesh") || !bone.has("name")) continue;
                    String name = bone.get("name").getAsString();
                    float[] pivot = new float[3];
                    if (bone.has("pivot")) {
                        JsonArray p = bone.getAsJsonArray("pivot");
                        for (int i = 0; i < 3; i++) pivot[i] = p.get(i).getAsFloat();
                    }
                    PolyMesh mesh;
                    try {
                        mesh = new PolyMesh(bone.getAsJsonObject("poly_mesh"), width, height, pivot);
                    } catch (RuntimeException error) {
                        throw new IllegalArgumentException("PolyMesh constructor failed in bone " + name, error);
                    }
                    JsonObject output = new JsonObject();
                    output.addProperty("name", name);
                    output.addProperty("vertexCount", mesh.getVertexCount());
                    output.addProperty("registeredByPolyMeshModel", mesh.getVertexCount() > 0);
                    output.add("absolutePivot", new Gson().toJsonTree(pivot));
                    String[] keys = {"bakedX", "bakedY", "bakedZ", "bakedU", "bakedV", "bakedNX", "bakedNY", "bakedNZ"};
                    float[][] arrays = new float[keys.length][];
                    for (int i = 0; i < keys.length; i++) arrays[i] = floats(mesh, keys[i]);
                    JsonArray vertices = new JsonArray();
                    for (int i = 0; i < mesh.getVertexCount(); i++) {
                        JsonArray row = new JsonArray();
                        for (float[] array : arrays) row.add(array[i]);
                        vertices.add(row);
                    }
                    output.add("vertices", vertices);
                    outputBones.add(output);
                }
            }
        }
        JsonArray columns = new JsonArray();
        for (String key : new String[]{"x", "y", "z", "u", "v", "nx", "ny", "nz"}) columns.add(key);
        result.add("columns", columns);
        new GsonBuilder().setPrettyPrinting().create().toJson(result, System.out);
        System.out.println();
    }
}
