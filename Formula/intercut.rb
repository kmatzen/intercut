class Intercut < Formula
  include Language::Python::Virtualenv

  desc "Build, validate and run FFmpeg pipelines"
  homepage "https://github.com/kmatzen/intercut"
  url "https://github.com/kmatzen/intercut/releases/download/v0.5.2/intercut-0.5.2.tar.gz"
  sha256 "798a027b06bd782915433c6516ed7201d996aba1efd35f65f69a8326f2679e3a"
  license "Apache-2.0"
  head "https://github.com/kmatzen/intercut.git", branch: "main"

  bottle do
    root_url "https://github.com/kmatzen/intercut/releases/download/v0.5.2"
    sha256 arm64_tahoe: "126837d18861136ef887c591115662c3784079adcd512d23001073a6f6be7697"
  end

  depends_on "ffmpeg"
  depends_on "pkgconf" => :build
  depends_on "python@3.14"
  depends_on "rpds-py" => :no_linkage

  resource "attrs" do
    url "https://files.pythonhosted.org/packages/9a/8e/82a0fe20a541c03148528be8cac2408564a6c9a0cc7e9171802bc1d26985/attrs-26.1.0.tar.gz"
    sha256 "d03ceb89cb322a8fd706d4fb91940737b6642aa36998fe130a9bc96c985eff32"
  end

  resource "jsonschema" do
    url "https://files.pythonhosted.org/packages/b3/fc/e067678238fa451312d4c62bf6e6cf5ec56375422aee02f9cb5f909b3047/jsonschema-4.26.0.tar.gz"
    sha256 "0c26707e2efad8aa1bfc5b7ce170f3fccc2e4918ff85989ba9ffa9facb2be326"
  end

  resource "jsonschema-specifications" do
    url "https://files.pythonhosted.org/packages/19/74/a633ee74eb36c44aa6d1095e7cc5569bebf04342ee146178e2d36600708b/jsonschema_specifications-2025.9.1.tar.gz"
    sha256 "b540987f239e745613c7a9176f3edb72b832a4ac465cf02712288397832b5e8d"
  end

  resource "referencing" do
    url "https://files.pythonhosted.org/packages/22/f5/df4e9027acead3ecc63e50fe1e36aca1523e1719559c499951bb4b53188f/referencing-0.37.0.tar.gz"
    sha256 "44aefc3142c5b842538163acb373e24cce6632bd54bdb01b21ad5863489f50d8"
  end

  def install
    # Older stable tarballs still use the source-only installation.
    native = (buildpath/"hatch_build.py").exist?
    ENV["INTERCUT_BUILD_NATIVE"] = "1" if native
    virtualenv_install_with_resources
    if native
      system libexec/"bin/python", "-I", "-c", <<~PYTHON
        from ffmpeg_sdk import _native
        assert _native.BUNDLED
        _native.diagnose()
      PYTHON
      return
    end

    system libexec/"bin/python", "-I", "-c", <<~PYTHON
      from ffmpeg_sdk._engine import ensure_ffir, ensure_surface
      ensure_ffir()
      ensure_surface()
    PYTHON
  end

  test do
    system bin/"intercut", "doctor", "--json"
    system "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x48:r=4:d=1", "-c:v", "ffv1", "in.mkv"
    system bin/"intercut", "run", "--backend", "libav", "--workdir", ".", "--probe-inputs", "--",
           "ffmpeg", "-i", "in.mkv", "-vf", "scale=32:24", "-c:v", "ffv1", "out.mkv"
    system bin/"intercut", "verify", "out.mkv", "--reference", "in.mkv", "--frames", "4", "--timestamps"
    assert_equal "32,24,4", shell_output("ffprobe -v error -count_frames -select_streams v:0 " \
                                        "-show_entries stream=width,height,nb_read_frames -of csv=p=0 out.mkv").strip
  end
end
