import numpy as np,onnx
from onnx import helper as h,TensorProto as T,numpy_helper as nh
rng=np.random.default_rng(12)
tensor=lambda name,dim:h.make_tensor_value_info(name,T.FLOAT,dim)
x=tensor('image',[1,16,64,64])
y=tensor('result',[1,16,1,1])
nodes=[];weights=[]
name='image'
for i in range(4):
    w='w'+str(i)
    weights.append(nh.from_array(rng.normal(0,0.08,(16,16,3,3)).astype('f'),w))
    nodes.append(h.make_node('Conv',[name,w],['z'+str(i)],pads=[1,1,1,1],kernel_shape=[3,3]))
    name='relu'+str(i)
    nodes.append(h.make_node('Relu',['z'+str(i)],[name]))
nodes.append(h.make_node('GlobalAveragePool',[name],['result']))
g=h.make_graph(nodes,'cdsp_probe',[x],[y],weights)
m=h.make_model(g,opset_imports=[h.make_opsetid('',13)],ir_version=8)
onnx.checker.check_model(m);onnx.save(m,'dsp.onnx')
rng.normal(size=(1,64,64,16)).astype('f').tofile('image.raw')
