---
library_name: pytorch
license: bsd-3-clause
tags:
- android
pipeline_tag: image-to-image

---

![](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/web-assets/model_demo.png)

# Real-ESRGAN-General-x4v3: Optimized for Qualcomm Devices

Real-ESRGAN is a machine learning model that upscales an image with minimal loss in quality.

This is based on the implementation of Real-ESRGAN-General-x4v3 found [here](https://github.com/xinntao/Real-ESRGAN/tree/master).
This repository contains pre-exported model files optimized for Qualcomm® devices. You can use the [Qualcomm® AI Hub Models](https://github.com/qualcomm/ai-hub-models/blob/v0.68.0/src/qai_hub_models/models/real_esrgan_general_x4v3) library to export with custom configurations. More details on model performance across various devices, can be found [here](#performance-summary).

Qualcomm AI Hub Models uses [Qualcomm AI Hub Workbench](https://workbench.aihub.qualcomm.com) to compile, profile, and evaluate this model. [Sign up](https://myaccount.qualcomm.com/signup) to run these models on a hosted Qualcomm® device.

## Getting Started
There are two ways to deploy this model on your device:

### Option 1: Download Pre-Exported Models

Below are pre-exported model assets ready for deployment.

| Runtime | Precision | Chipset | SDK Versions | Download |
|---|---|---|---|---|
| ONNX | float | Universal | QAIRT 2.51, ONNX Runtime 1.30.0 | [Download](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-onnx-float.zip)
| ONNX | w8a8 | Universal | QAIRT 2.51, ONNX Runtime 1.30.0 | [Download](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-onnx-w8a8.zip)
| QNN_DLC | float | Universal | QAIRT 2.51 | [Download](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-qnn_dlc-float.zip)
| QNN_DLC | w8a8 | Universal | QAIRT 2.51 | [Download](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-qnn_dlc-w8a8.zip)
| TFLITE | float | Universal | QAIRT 2.51 | [Download](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-tflite-float.zip)
| TFLITE | w8a8 | Universal | QAIRT 2.51 | [Download](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-tflite-w8a8.zip)

For more device-specific assets and performance metrics, visit **[Real-ESRGAN-General-x4v3 on Qualcomm® AI Hub](https://aihub.qualcomm.com/models/real_esrgan_general_x4v3)**.


### Option 2: Export with Custom Configurations

Use the [Qualcomm® AI Hub Models](https://github.com/qualcomm/ai-hub-models/blob/v0.68.0/src/qai_hub_models/models/real_esrgan_general_x4v3) Python library to compile and export the model with your own:
- Custom weights (e.g., fine-tuned checkpoints)
- Custom input shapes
- Target device and runtime configurations

This option is ideal if you need to customize the model beyond the default configuration provided here.

See our repository for [Real-ESRGAN-General-x4v3 on GitHub](https://github.com/qualcomm/ai-hub-models/blob/v0.68.0/src/qai_hub_models/models/real_esrgan_general_x4v3) for usage instructions.

## Model Details

**Model Type:** Model_use_case.super_resolution

**Model Stats:**
- Input resolution: 128x128
- Model checkpoint: realesr-general-x4v3
- Model size (float): 4.65 MB
- Model size (w8a8): 1.25 MB
- Number of parameters: 1.21M

## Performance Summary
| Model | Runtime | Precision | Chipset | Inference Time (ms) | Peak Memory Range (MB) | Primary Compute Unit
|---|---|---|---|---|---|---
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® 8 Elite Gen 5 For Galaxy Mobile | 2.749 ms | 0 - 146 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® 8 Elite For Galaxy Mobile | 3.509 ms | 0 - 144 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® X2 Elite | 3.442 ms | 8 - 8 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® X Elite | 6.161 ms | 6 - 6 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® 8 Gen 3 Mobile | 4.54 ms | 6 - 184 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® 8 Gen 1 Mobile | 9.482 ms | 6 - 207 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Qualcomm® Dragonwing™ IQ-8275 | 10.626 ms | 6 - 11 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Qualcomm® Dragonwing™ QCS8550 (Proxy) | 5.927 ms | 6 - 69 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Qualcomm® QCS8450 | 9.482 ms | 6 - 207 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Qualcomm® Dragonwing™ IQ-9075 | 9.272 ms | 8 - 12 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Qualcomm® Dragonwing™ IQ-X7181 | 6.161 ms | 6 - 6 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Qualcomm® Dragonwing™ Q-8750 | 3.509 ms | 0 - 144 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® 8 Elite Extreme Gen 6 Mobile | 2.195 ms | 0 - 146 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | float | Snapdragon® 8 Elite Gen 6 Mobile | 2.487 ms | 0 - 148 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 8 Elite Gen 5 For Galaxy Mobile | 0.71 ms | 0 - 48 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 8 Elite For Galaxy Mobile | 0.955 ms | 0 - 52 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® X2 Elite | 0.848 ms | 3 - 3 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® X Elite | 1.806 ms | 2 - 2 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 8 Gen 3 Mobile | 1.213 ms | 0 - 168 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 8 Gen 1 Mobile | 2.815 ms | 0 - 78 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ QCS6490 | 6.303 ms | 1 - 5 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ IQ-8275 | 1.881 ms | 0 - 4 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ QCS8550 (Proxy) | 1.742 ms | 0 - 3 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® QCS8450 | 2.815 ms | 0 - 78 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ IQ-9075 | 1.801 ms | 0 - 4 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ IQ-X7181 | 1.806 ms | 2 - 2 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ Q-6690 | 25.658 ms | 2 - 158 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ Q-7790 | 2.413 ms | 0 - 151 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Qualcomm® Dragonwing™ Q-8750 | 0.955 ms | 0 - 52 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 7 Gen 4 Mobile | 2.413 ms | 0 - 151 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 8 Elite Extreme Gen 6 Mobile | 0.604 ms | 0 - 50 MB | NPU
| Real-ESRGAN-General-x4v3 | ONNX | w8a8 | Snapdragon® 8 Elite Gen 6 Mobile | 0.707 ms | 0 - 154 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® 8 Elite Gen 5 For Galaxy Mobile | 2.282 ms | 0 - 150 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® 8 Elite For Galaxy Mobile | 3.207 ms | 0 - 149 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® X2 Elite | 3.475 ms | 0 - 0 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® X Elite | 6.185 ms | 0 - 0 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® 8 Gen 3 Mobile | 4.273 ms | 0 - 173 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® 8 Gen 1 Mobile | 8.678 ms | 0 - 89 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® Dragonwing™ IQ-8275 | 9.979 ms | 0 - 6 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® Dragonwing™ QCS8550 (Proxy) | 5.686 ms | 0 - 2 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® QCS8450 | 8.678 ms | 0 - 89 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® Dragonwing™ IQ-9075 | 8.733 ms | 0 - 5 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® Dragonwing™ IQ-X7181 | 6.185 ms | 0 - 0 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® Dragonwing™ Q-8750 | 3.207 ms | 0 - 149 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Qualcomm® SA8295P | 9.442 ms | 0 - 51 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® 8 Elite Extreme Gen 6 Mobile | 2.014 ms | 0 - 42 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | float | Snapdragon® 8 Elite Gen 6 Mobile | 2.461 ms | 0 - 145 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 8 Elite Gen 5 For Galaxy Mobile | 0.67 ms | 0 - 41 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 8 Elite For Galaxy Mobile | 0.923 ms | 0 - 40 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® X2 Elite | 0.952 ms | 0 - 0 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® X Elite | 1.969 ms | 0 - 0 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 8 Gen 3 Mobile | 1.237 ms | 0 - 163 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 8 Gen 1 Mobile | 2.72 ms | 0 - 70 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ QCS6490 | 5.763 ms | 0 - 3 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ IQ-8275 | 1.879 ms | 0 - 4 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ QCS8550 (Proxy) | 1.759 ms | 0 - 2 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® QCS8450 | 2.72 ms | 0 - 70 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ IQ-9075 | 1.832 ms | 0 - 3 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ IQ-X7181 | 1.969 ms | 0 - 0 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ Q-6690 | 24.915 ms | 0 - 149 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ Q-7790 | 2.462 ms | 0 - 144 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® Dragonwing™ Q-8750 | 0.923 ms | 0 - 40 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Qualcomm® SA8295P | 3.11 ms | 0 - 48 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 7 Gen 4 Mobile | 2.462 ms | 0 - 144 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 8 Elite Extreme Gen 6 Mobile | 0.601 ms | 0 - 44 MB | NPU
| Real-ESRGAN-General-x4v3 | QNN_DLC | w8a8 | Snapdragon® 8 Elite Gen 6 Mobile | 0.691 ms | 0 - 148 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Snapdragon® 8 Elite Gen 5 For Galaxy Mobile | 2.361 ms | 0 - 154 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Snapdragon® 8 Elite For Galaxy Mobile | 3.219 ms | 0 - 156 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Snapdragon® 8 Gen 3 Mobile | 4.264 ms | 0 - 175 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Snapdragon® 8 Gen 1 Mobile | 8.589 ms | 3 - 94 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® Dragonwing™ IQ-8275 | 9.986 ms | 3 - 12 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® Dragonwing™ QCS8550 (Proxy) | 5.669 ms | 3 - 5 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® SA8775P | 74.599 ms | 3 - 18 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® SA8650P | 74.599 ms | 3 - 18 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® SA8255P | 74.599 ms | 3 - 18 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® QCS8450 | 8.589 ms | 3 - 94 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® Dragonwing™ IQ-9075 | 8.75 ms | 3 - 11 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® Dragonwing™ Q-8750 | 3.219 ms | 0 - 156 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® SA7255P | 199.393 ms | 3 - 17 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Qualcomm® SA8295P | 9.446 ms | 3 - 57 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Snapdragon® 8 Elite Extreme Gen 6 Mobile | 1.999 ms | 0 - 44 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | float | Snapdragon® 8 Elite Gen 6 Mobile | 2.462 ms | 0 - 148 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 8 Elite Gen 5 For Galaxy Mobile | 0.67 ms | 0 - 42 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 8 Elite For Galaxy Mobile | 0.928 ms | 0 - 40 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 8 Gen 3 Mobile | 1.236 ms | 0 - 161 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 8 Gen 1 Mobile | 2.809 ms | 0 - 72 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ QCS6490 | 5.582 ms | 1 - 5 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ IQ-8275 | 1.883 ms | 0 - 6 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ QCS8550 (Proxy) | 1.767 ms | 0 - 2 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® SA8775P | 76.52 ms | 4 - 23 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® SA8650P | 76.52 ms | 4 - 23 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® SA8255P | 76.52 ms | 4 - 23 MB | GPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® QCS8450 | 2.809 ms | 0 - 72 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ IQ-9075 | 1.832 ms | 0 - 5 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ Q-6690 | 24.623 ms | 1 - 151 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ Q-7790 | 2.469 ms | 0 - 146 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® Dragonwing™ Q-8750 | 0.928 ms | 0 - 40 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Qualcomm® SA8295P | 3.11 ms | 0 - 48 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 7 Gen 4 Mobile | 2.469 ms | 0 - 146 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 8 Elite Extreme Gen 6 Mobile | 0.606 ms | 0 - 43 MB | NPU
| Real-ESRGAN-General-x4v3 | TFLITE | w8a8 | Snapdragon® 8 Elite Gen 6 Mobile | 0.703 ms | 0 - 148 MB | NPU

## License
* The license for the original implementation of Real-ESRGAN-General-x4v3 can be found
  [here](https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE).

## References
* [Real-ESRGAN: Training Real-World Blind Super-Resolution with Pure Synthetic Data](https://arxiv.org/abs/2107.10833)
* [Source Model Implementation](https://github.com/xinntao/Real-ESRGAN/tree/master)

## Community
* Join [our AI Hub Slack community](https://aihub.qualcomm.com/community/slack) to collaborate, post questions and learn more about on-device AI.
* For questions or feedback please [reach out to us](mailto:ai-hub-support@qti.qualcomm.com).
