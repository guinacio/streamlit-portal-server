"""An ordinary Gradio app. It knows nothing about the portal."""

import sys
import time

import gradio as gr


def count(name):
    for number in range(1, 4):
        time.sleep(0.2)
        yield f"Hello {name}, step {number}"


with gr.Blocks(title="Plain Gradio app") as demo:
    name = gr.Textbox(label="Your name")
    out = gr.Textbox(label="Answer")
    gr.Button("Greet").click(count, name, out)

demo.launch(server_name="127.0.0.1", server_port=int(sys.argv[1]), quiet=True)
