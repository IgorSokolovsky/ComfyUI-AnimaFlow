"""Small API-format workflows in the shapes the one-click pictures have to fill."""


def node(class_type, **inputs):
    return {"class_type": class_type, "inputs": inputs}


def z_image():
    """The size comes through links from a node that keeps it as JSON."""
    return {
        "1": node("UNETLoader", unet_name="model.safetensors"),
        "2": node("CLIPLoader", clip_name="clip.safetensors"),
        "3": node("VAELoader", vae_name="vae.safetensors"),
        "4": node("CLIPTextEncode", text="user positive", clip=["2", 0]),
        "5": node("CLIPTextEncode", text="user negative", clip=["2", 0]),
        "6": node("SizePicker", size='{"w": 1024, "h": 1024, "label": "square"}'),
        "7": node("EmptySD3LatentImage", width=["6", 0], height=["6", 1], batch_size=1),
        "8": node("KSampler", model=["1", 0], positive=["4", 0], negative=["5", 0], latent_image=["7", 0], seed=1),
        "9": node("VAEDecode", samples=["8", 0], vae=["3", 0]),
        "10": node("SaveImage", images=["9", 0], filename_prefix="mine"),
    }


def qwen_edit():
    """Image to edit in the encoder, a scaled reference latent and an optional speed LoRA."""
    return {
        "1": node("UNETLoader", unet_name="model.safetensors"),
        "2": node("CLIPLoader", clip_name="clip.safetensors"),
        "3": node("VAELoader", vae_name="vae.safetensors"),
        "4": node("LoraLoaderModelOnly", model=["1", 0], lora_name="speed.safetensors", strength_model=1.0),
        "5": node("LoadImage", image="users own.png"),
        "6": node("ImageScaleToTotalPixels", image=["5", 0], megapixels=1.0),
        "7": node("TextEncodeQwenImageEdit", prompt="user positive", clip=["2", 0], vae=["3", 0], image=["6", 0]),
        "8": node("TextEncodeQwenImageEdit", prompt="user negative", clip=["2", 0]),
        "9": node("VAEEncode", pixels=["6", 0], vae=["3", 0]),
        "10": node("ReferenceLatent", conditioning=["7", 0], latent=["9", 0]),
        "11": node("SizePicker", size='{"w": 3008, "h": 1088}'),
        "12": node("EmptySD3LatentImage", width=["11", 0], height=["11", 1], batch_size=1),
        "13": node("KSampler", model=["4", 0], positive=["10", 0], negative=["8", 0], latent_image=["12", 0], seed=1),
        "14": node("VAEDecode", samples=["13", 0], vae=["3", 0]),
        "15": node("SaveImage", images=["14", 0], filename_prefix="mine"),
    }


def h3_image():
    """One conditioning node with the prompt and the size; its second output is the latent. The text
    comes through a chain. The second Load Image node was bypassed, so it is already gone."""
    return {
        "1": node("UNETLoader", unet_name="model.safetensors"),
        "2": node("CLIPLoader", clip_name="clip.safetensors"),
        "3": node("VAELoader", vae_name="vae.safetensors"),
        "4": node("PrimitiveStringMultiline", value="user positive"),
        "5": node("StringReplace", string=["4", 0], find="a", replace="b"),
        "6": node("Switch", on_false=["4", 0], on_true=["5", 0], switch=True),
        "7": node("LoadImage", image="users own.png"),
        "8": node("SizeFromRatio", width=1344, height=768),
        "9": node("MiniMaxH3ImageConditioning", clip=["2", 0], vae=["3", 0], prompt=["6", 0],
                  image_1=["7", 0], width=["8", 0], height=["8", 1]),
        "10": node("KSampler", model=["1", 0], positive=["9", 0], negative=["9", 0], latent_image=["9", 1], seed=1),
        "11": node("VAEDecode", samples=["10", 0], vae=["3", 0]),
        "12": node("PreviewImage", images=["11", 0]),
    }


def video(**resolution):
    """An EasyMedia video workflow: one editor, one project and a node that only combines the result."""
    if not resolution:
        resolution = {"resolution": "width x height (megapixels)", "resolution.aspect_ratio": "9:16 (Portrait Widescreen)",
                      "resolution.megapixels": 1}
    return {
        "1": node("easy modelLoaderPack", vae_name="vae.safetensors"),
        "2": node("easy multiTrackEditor", format="MiniMax", track_data="{}", **resolution),
        "3": node("easy multitrackProject", tracks_info=["2", 0], model_loader=["1", 0], project_name="Mine",
                  project_save="override", segment_start_number=1, segment_count=-1, seed=1, upscale_by=1.25,
                  sampling_mode="single", **{"1st_pass_only": True}),
        "4": node("easy multitrackProjectVideoCombine", project_name=["3", 0]),
        "5": node("SaveVideo", video=["4", 0]),
    }
