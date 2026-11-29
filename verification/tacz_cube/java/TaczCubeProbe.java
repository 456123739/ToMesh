import com.google.gson.Gson;
import com.tacz.guns.client.resource.pojo.model.FaceUVsItem;
import org.joml.Vector3f;
import org.joml.Matrix4f;
import com.mojang.blaze3d.vertex.PoseStack;
import java.lang.reflect.*;

/** Dumps actual TaCZ BedrockCubeBox / BedrockCubePerFace polygon arrays. */
public class TaczCubeProbe {
    static Object[] polys(Object cube) throws Exception {
        Field f = cube.getClass().getDeclaredField("polygons");
        f.setAccessible(true);
        return (Object[]) f.get(cube);
    }
    static void dump(String label, Object cube) throws Exception {
        System.out.println("CUBE " + label);
        Object[] ps = polys(cube);
        for (int i = 0; i < ps.length; i++) {
            if (ps[i] == null) continue;
            Object p = ps[i];
            Field vf = p.getClass().getDeclaredField("vertices");
            vf.setAccessible(true);
            Object[] vs = (Object[]) vf.get(p);
            Field nf = p.getClass().getDeclaredField("normal");
            nf.setAccessible(true);
            Vector3f n = (Vector3f) nf.get(p);
            System.out.printf("POLY %d N %.9f %.9f %.9f%n", i, n.x, n.y, n.z);
            for (Object v : vs) {
                Field pf = v.getClass().getDeclaredField("pos");
                pf.setAccessible(true);
                Vector3f pos = (Vector3f) pf.get(v);
                Field uf = v.getClass().getDeclaredField("u");
                Field vv = v.getClass().getDeclaredField("v");
                uf.setAccessible(true); vv.setAccessible(true);
                System.out.printf("V %.9f %.9f %.9f %.9f %.9f%n",
                        pos.x, pos.y, pos.z, uf.getFloat(v), vv.getFloat(v));
            }
        }
    }
    public static void main(String[] args) throws Exception {
        dump("box", new com.tacz.guns.client.model.bedrock.BedrockCubeBox(
                0, 0, 0, -3, 0, 2, 3, 4, 0.25f, false, 64, 64));
        dump("box_mirror", new com.tacz.guns.client.model.bedrock.BedrockCubeBox(
                0, 0, 0, -3, 0, 2, 3, 4, 0.25f, true, 64, 64));
        String json = "{\"east\":{\"uv\":[0,0],\"uv_size\":[2,2]},"
                + "\"west\":{\"uv\":[8,0],\"uv_size\":[2,2]},"
                + "\"up\":{\"uv\":[0,4],\"uv_size\":[2,2]},"
                + "\"down\":{\"uv\":[8,8],\"uv_size\":[2,2]},"
                + "\"north\":{\"uv\":[4,0],\"uv_size\":[2,2]},"
                + "\"south\":{\"uv\":[4,4],\"uv_size\":[2,2]}}";
        FaceUVsItem faces = new Gson().fromJson(json, FaceUVsItem.class);
        dump("face", new com.tacz.guns.client.model.bedrock.BedrockCubePerFace(
                0, -3, 0, 2, 3, 4, 0.25f, 64, 64, faces));
        com.tacz.guns.client.model.bedrock.BedrockPart part =
                new com.tacz.guns.client.model.bedrock.BedrockPart(null);
        part.setPos(0f, 6.88987f - 5.84161f, 0.16073f - 3.91707f);
        part.xRot = (float)(45.0 * Math.PI / 180.0);
        PoseStack ps = new PoseStack();
        part.translateAndRotateAndScale(ps);
        Matrix4f m = ps.last().m_252922_();
        Object cube = new com.tacz.guns.client.model.bedrock.BedrockCubeBox(
                0, 0, -0.25f, 5.84161f - 0.94073f - 0.125f, 3.93205f - 0.16073f,
                0.5f, 0.125f, 0.5f, 0f, false, 128, 128);
        Object[] ps2 = polys(cube);
        System.out.println("CUBE rotated");
        for (int i = 0; i < ps2.length; i++) {
            Object p = ps2[i];
            if (p == null) continue;
            Field vf = p.getClass().getDeclaredField("vertices"); vf.setAccessible(true);
            Object[] vs = (Object[]) vf.get(p);
            Field nf = p.getClass().getDeclaredField("normal"); nf.setAccessible(true);
            Vector3f n = new Vector3f((Vector3f)nf.get(p)); n.mul(new org.joml.Matrix3f(m));
            System.out.printf("POLY %d N %.9f %.9f %.9f%n", i, n.x, n.y, n.z);
            for (Object v : vs) {
                Field pf = v.getClass().getDeclaredField("pos"); pf.setAccessible(true);
                Vector3f pos = new Vector3f((Vector3f)pf.get(v)); pos.mul(1.0f/16.0f); m.transformPosition(pos);
                Field uf = v.getClass().getDeclaredField("u"); Field vv = v.getClass().getDeclaredField("v");
                uf.setAccessible(true); vv.setAccessible(true);
                System.out.printf("V %.9f %.9f %.9f %.9f %.9f%n",
                        pos.x, pos.y, pos.z, uf.getFloat(v), vv.getFloat(v));
            }
        }
    }
}
