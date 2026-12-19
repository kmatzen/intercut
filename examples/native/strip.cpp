// Print one horizontal PPM contact sheet. Usage: strip VIDEO INDEX [INDEX ...]
#include <ffir_video.hpp>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

int main(int argc, char **argv) try {
    if (argc < 3)
        throw std::invalid_argument("Usage: strip VIDEO INDEX [INDEX ...] > strip.ppm");
    std::vector<ffir::Frame> frames;
    {
        ffir::VideoReader reader(argv[1]);
        for (int i = 2; i < argc; ++i) {
            const std::string arg = argv[i];
            if (arg.empty() || arg.find_first_not_of("0123456789") != std::string::npos)
                throw std::invalid_argument("Expected a nonnegative frame number");
            const auto index = std::stoll(arg);
            reader.seek(index);
            auto frame = reader.read();
            if (!frame)
                throw std::runtime_error("End of video");
            const auto &info = frame.info;
            if (info.width != reader.info.width || info.height != reader.info.height)
                throw std::runtime_error("Expected constant frame dimensions");
            std::cerr << index << " ";
            if (info.pts == INT64_MIN)
                std::cerr << "unknown\n";
            else
                std::cerr << info.pts << " * " << info.tb_num << "/" << info.tb_den << " s\n";
            frames.push_back(frame.convert("rgb24"));
        }
    } // The converted frames own their buffers independently of the reader.

    const auto &info = frames.front().info;
    std::cout << "P6\n" << frames.size() * info.width << " " << info.height << "\n255\n";
    for (int y = 0; y < info.height; ++y) {
        for (const auto &frame : frames) {
            int stride;
            const auto *pixels = frame.plane(0, stride);
            if (!pixels)
                throw std::runtime_error("Missing RGB plane");
            const auto *row = pixels + static_cast<std::ptrdiff_t>(y) * stride;
            std::cout.write(reinterpret_cast<const char *>(row), info.width * 3);
        }
    }
    return std::cout.flush() ? 0 : 1;
} catch (const std::exception &error) {
    std::cerr << error.what() << "\n";
    return 1;
}
