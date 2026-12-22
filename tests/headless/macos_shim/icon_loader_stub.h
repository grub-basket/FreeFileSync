#pragma once
#include <zen/zstring.h>
#include <wx+/image_holder.h>
namespace fff
{
zen::FileIconHolder getIconByTemplatePath(const Zstring& templatePath, int maxSize);
zen::FileIconHolder getFileIcon(const Zstring& filePath, int maxSize);
zen::ImageHolder getThumbnailImage(const Zstring& filePath, int maxSize);
}
