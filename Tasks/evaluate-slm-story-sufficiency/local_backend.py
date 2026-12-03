"""Offline, pretrained next-token scoring; no adapters, training or generation."""

import math


def binary_score(logprobs):
    if len(logprobs) != 2 or any(not math.isfinite(p) or p > 0 for p in logprobs):
        raise ValueError("Both class log probabilities must be finite and nonpositive.")
    offset = max(logprobs)
    weights = [math.exp(p - offset) for p in logprobs]
    return {
        "score": weights[1] / sum(weights),
        "prediction": int(logprobs[1] >= logprobs[0]),
        "class_logprobs": list(logprobs),
        "class_probability_mass": sum(math.exp(p) for p in logprobs),
    }


class LocalBackend:
    def __init__(self, name, cache, config, load_model=False):
        from model_adapters import snapshot_for
        from transformers import AutoTokenizer

        self.name = name
        self.config = config
        self.snapshot = snapshot_for(cache, name)
        self.tokenizer = AutoTokenizer.from_pretrained(
            self.snapshot, local_files_only=True, trust_remote_code=False,
        )
        self.model = None
        if load_model:
            import torch
            from transformers import (
                AutoModelForCausalLM, AutoModelForImageTextToText, BitsAndBytesConfig,
            )

            if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
                raise ValueError("A BF16-capable CUDA GPU is required; no CPU fallback.")
            torch.manual_seed(config["seed"])
            torch.cuda.manual_seed_all(config["seed"])
            auto = AutoModelForCausalLM if name == "phi" else AutoModelForImageTextToText
            self.model = auto.from_pretrained(
                self.snapshot, local_files_only=True, trust_remote_code=False,
                dtype=torch.bfloat16, attn_implementation="eager",
                device_map={"": torch.cuda.current_device()},
                quantization_config=BitsAndBytesConfig(
                    load_in_4bit=True, bnb_4bit_quant_type="nf4",
                    bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16,
                ),
            )
            self.model.requires_grad_(False)
            self.model.eval()
            if hasattr(self.model.config, "reference_compile"):
                self.model.config.reference_compile = False

    def encoded_messages(self, messages):
        if [m["role"] for m in messages] != ["system", "user"]:
            raise ValueError("Exactly System and User messages are required.")
        rendered = self.tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False,
        )
        tokens = self.tokenizer.encode(rendered, add_special_tokens=False)
        if not tokens:
            raise ValueError("Complete chat prompt is empty.")
        return rendered, tokens

    def count(self, messages):
        return len(self.encoded_messages(messages)[1])

    def inputs(self, messages):
        rendered, tokens = self.encoded_messages(messages)
        if len(tokens) > self.config["max_input_tokens"]:
            raise ValueError(
                f"{self.name} chat prompt requires {len(tokens)} tokens; "
                f"input limit is {self.config['max_input_tokens']}. "
                "Run the tokenizer-only plan stage; no truncation or dropped rows."
            )
        classes = []
        for label in ("0", "1"):
            completion = self.tokenizer.encode(rendered + label, add_special_tokens=False)
            if completion[:-1] != tokens or len(completion) != len(tokens) + 1:
                raise ValueError("Class labels must each extend the exact chat prefix by one token.")
            classes.append(completion[-1])
        if classes[0] == classes[1]:
            raise ValueError("Class token IDs must be distinct.")
        return tokens, classes

    def measure(self, messages):
        return len(self.inputs(messages)[0])

    def score(self, messages):
        import torch

        if self.model is None:
            raise ValueError("Model weights were not loaded.")
        tokens, classes = self.inputs(messages)
        device = self.model.get_input_embeddings().weight.device
        ids = torch.tensor([tokens], dtype=torch.long, device=device)
        with torch.inference_mode():
            output = self.model(
                input_ids=ids, attention_mask=torch.ones_like(ids), use_cache=False, logits_to_keep=1,
            )
            probabilities = output.logits[0, -1].float().log_softmax(dim=-1)
            logprobs = [float(probabilities[index].item()) for index in classes]
        return {**binary_score(logprobs), "input_tokens": len(tokens)}
