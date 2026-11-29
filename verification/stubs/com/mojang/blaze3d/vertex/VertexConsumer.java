package com.mojang.blaze3d.vertex;
import org.joml.Matrix3f;
import org.joml.Matrix4f;
public interface VertexConsumer {
 VertexConsumer vertex(double x,double y,double z);
 VertexConsumer vertex(Matrix4f matrix,float x,float y,float z);
 VertexConsumer color(float r,float g,float b,float a);
 VertexConsumer uv(float u,float v);
 VertexConsumer overlayCoords(int overlay);
 VertexConsumer uv2(int light);
 VertexConsumer normal(float x,float y,float z);
 VertexConsumer normal(Matrix3f matrix,float x,float y,float z);
 void endVertex();
}
