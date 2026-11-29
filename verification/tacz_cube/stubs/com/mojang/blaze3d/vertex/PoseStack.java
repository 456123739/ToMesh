package com.mojang.blaze3d.vertex;
import org.joml.Matrix3f;
import org.joml.Matrix4f;
import org.joml.Quaternionf;
import java.util.ArrayDeque;
import java.util.Deque;

/** Minimal MC PoseStack with the same post-multiply semantics. */
public class PoseStack {
    private Matrix4f current = new Matrix4f();
    private final Deque<Matrix4f> stack = new ArrayDeque<>();
    public void m_85836_(){ stack.push(new Matrix4f(current)); }
    public void m_85849_(){ current = stack.pop(); }
    public void m_252880_(float x,float y,float z){ current.translate(x,y,z); }
    public void m_252781_(Quaternionf q){ current.rotate(q); }
    public void m_85841_(float x,float y,float z){ current.scale(x,y,z); }
    public Pose m_85850_(){ return new Pose(current); }
    public Pose last(){ return new Pose(current); }
    public static class Pose {
        private final Matrix4f matrix;
        public Pose(Matrix4f m){ matrix = new Matrix4f(m); }
        public Matrix4f m_252922_(){ return new Matrix4f(matrix); }
        public Matrix3f m_252943_(){ return new Matrix3f(matrix); }
    }
}
