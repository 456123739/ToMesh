package net.minecraft.core;
import org.joml.Vector3f;
public enum Direction {
    DOWN(0,-1,0), UP(0,1,0), NORTH(0,0,-1), SOUTH(0,0,1), WEST(-1,0,0), EAST(1,0,0);
    private final Vector3f normal;
    Direction(float x,float y,float z){ normal = new Vector3f(x,y,z); }
    public Vector3f m_253071_(){ return new Vector3f(normal); }
}
