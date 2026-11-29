package com.mojang.blaze3d.vertex;
import org.joml.Matrix3f;
import org.joml.Matrix4f;
public final class PoseStack {
 public static final class Pose {
  public Matrix4f pose() { throw new UnsupportedOperationException("No pose/render operations in CPU bake probe"); }
  public Matrix3f normal() { throw new UnsupportedOperationException("No pose/render operations in CPU bake probe"); }
 }
}
