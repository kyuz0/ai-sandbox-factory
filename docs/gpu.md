# GPU access

GPU access is **off by default**. In **Resources & environment → GPU access**,
select the GPUs this sandbox may use, then review and apply. Factory checks the
devices and host setup before applying the change. Removing every selection turns
access off. Changing access replaces the main agent container and interrupts its
tasks; project files, private home and saved chats are kept.

GPU access shares host hardware, driver interfaces, memory and compute. It does
not reserve a GPU, limit its memory or provide a separate virtual GPU. The
gateway and credential companions receive no GPU grants.

## Host setup

| Host GPU | Required setup |
| --- | --- |
| NVIDIA on Linux | Working host NVIDIA driver and NVIDIA Container Toolkit. Podman uses CDI; Docker needs the toolkit configured for its daemon. |
| AMD on Linux | Working kernel driver and readable/writable render and `/dev/kfd` devices. The grant includes graphics and ROCm/HIP compute interfaces. |
| Intel on Linux | Working kernel driver and a readable/writable render device. |
| NVIDIA in WSL2 | Configure the driver and toolkit for the local engine in the **same WSL distribution** running Factory. Remote engines are not supported by this control. |
| macOS | This control does not provide GPU rendering passthrough. Podman’s experimental Vulkan compute path does not supply Blender Cycles Metal support to Linux containers. |

For NVIDIA Podman setup, follow the [NVIDIA toolkit installation guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
and [CDI guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html).
Generate the specification on the host running the engine:

```sh
sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml
nvidia-ctk cdi list
```

Regenerate it after changing drivers or GPU configuration. Factory checks the
selected UUID and referenced host paths; it does not install drivers or repair
host permissions automatically. For Docker, use the toolkit’s Docker setup steps.

For AMD/Intel, your host user must already have device access, commonly through
the `render` or `video` group. Sign in again after changing group membership.
Rootless Podman needs `crun` when supplementary groups are required. Factory
keeps existing group access only when necessary; it never changes device modes.

**AMD compute uses `/dev/kfd`, which is shared across AMD GPUs.** Selecting an AMD
render device does not establish hardware isolation from other AMD GPUs. See
[AMD’s container setup](https://rocm.docs.amd.com/projects/install-on-linux/en/latest/how-to/docker.html).

## Applications inside the sandbox

Exposing hardware does not install application drivers or select a rendering
backend. Install the application and its compatible userspace libraries through
your profile or a reviewed package request. Package installations made only in
the running container are lost when it is replaced; put permanent dependencies
in a profile.

For Blender Cycles, select a backend supported by that GPU and Blender build:
CUDA/OptiX for NVIDIA, HIP for supported AMD hardware, or oneAPI for supported
Intel hardware. Some Intel integrated GPUs support Mesa graphics but not Cycles
oneAPI. Check Blender’s detected devices and run a small render before relying
on acceleration. See [Blender GPU rendering](https://docs.blender.org/manual/en/latest/render/cycles/gpu_rendering.html).

## CLI and agent requests

List this host’s GPU identifiers:

```sh
ai-sandbox-factory gpu list --json
```

Pass a listed identifier to `create --gpu IDENTIFIER`; repeat `--gpu` to select
several. For an existing sandbox, use the normal reviewed settings update with
`{"gpus":["IDENTIFIER"]}` or `{"gpus":[]}` to remove access. Device paths,
GPU indices and `all` are not accepted. A missing or changed GPU stops startup
with setup guidance; Factory never silently substitutes another device.
If a stopped container's device mappings or CDI edits have changed, review and
recreate it before starting. An already running container remains accessible.

With an updated Factory helper, the agent’s `sandbox_request` tool advertises
`add_gpu_access`. The sandbox reference lists detected identifiers and explains
how to request them. Requests add only the listed GPUs, preserve existing grants,
and require Factory review before access changes. They cannot install host
drivers or supply engine flags. Use the schema advertised by the installed tool;
update older sandbox containers if the capability is absent.

GPU grants are local to the sandbox. Copying or exporting settings does not grant
GPUs to the new sandbox; select its hardware explicitly during setup.
