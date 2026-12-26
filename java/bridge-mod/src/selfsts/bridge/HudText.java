package selfsts.bridge;

import com.google.gson.JsonElement;
import com.google.gson.JsonParser;
import com.megacrit.cardcrawl.core.Settings;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** The bridge sends English labels, including adjacent phrases merged into one coloured segment. */
final class HudText {
  private static final Map<String, String> ENGLISH = load("ENG", true);
  private static final Map<Settings.GameLanguage, HudText> LANGUAGES = new ConcurrentHashMap<>();
  private static final Pattern NODE = Pattern.compile(Pattern.quote(ENGLISH.get("map.position"))
      .replace("{room}", "\\E(.+)\\Q").replace("{n}", "\\E(\\d+)(?:st|nd|rd|th)\\Q"));

  private final Map<String, String> strings;
  private final Map<String, String> labels = new HashMap<>();
  private final Map<Pattern, String> formats = new LinkedHashMap<>();

  private static Map<String, String> load(String language, boolean bundled) {
    Map<String, String> result = new LinkedHashMap<>();
    String directory = System.getProperty("selfsts.hud.localization");
    String file = language + ".json";
    try {
      InputStream stream;
      if (bundled || directory == null) {
        stream = HudText.class.getResourceAsStream("localization/" + file);
        if (stream == null) return result;
      } else {
        Path path = Paths.get(directory, file);
        if (!Files.isRegularFile(path)) return result;
        stream = Files.newInputStream(path);
      }
      try (Reader reader = new InputStreamReader(stream, StandardCharsets.UTF_8)) {
        for (Map.Entry<String, JsonElement> entry : new JsonParser().parse(reader).getAsJsonObject().entrySet()) {
          JsonElement value = entry.getValue();
          if (value.isJsonPrimitive() && value.getAsJsonPrimitive().isString() && !value.getAsString().isEmpty()) {
            result.put(entry.getKey(), value.getAsString());
          }
        }
      }
    } catch (IOException | RuntimeException e) {
      System.err.println("selfsts hud: " + file + ": " + e);
    }
    return result;
  }

  private HudText(Settings.GameLanguage language) {
    strings = new HashMap<>(ENGLISH);
    strings.putAll(load("ENG", false));
    if (language != Settings.GameLanguage.ENG) {
      strings.putAll(load(language.name(), false));
    }
    if (strings.equals(ENGLISH)) return;
    ENGLISH.forEach((key, source) -> {
      String target = strings.get(key);
      if (key.startsWith("format.")) {
        Pattern pattern = Pattern.compile(Pattern.quote(source).replace("{0}", "\\E(.+)\\Q"));
        formats.put(pattern, target);
      } else if (!source.equals(target)) {
        labels.put(source, target);
      }
    });
  }

  static HudText current() {
    Settings.GameLanguage language = Settings.language;
    return LANGUAGES.computeIfAbsent(language == null ? Settings.GameLanguage.ENG : language, HudText::new);
  }

  static String get(String key) {
    return current().strings.get(key);
  }

  static String title(String key, String title) {
    return title != null && title.equals(ENGLISH.get(key)) ? get(key) : title;
  }

  void translate(Advisor.Payload p) {
    if (labels.isEmpty() && formats.isEmpty()) return;
    if (p.lines != null) translateLines(p.lines);
    if (p.log != null) {
      for (LogPanel.Row row : p.log.rows) {
        row.room = labels.getOrDefault(row.room, row.room);
        translateLines(row.lines);
      }
    }
  }

  private void translateLines(List<HudOverlay.Line> lines) {
    for (HudOverlay.Line line : lines) {
      line.texts.replaceAll(this::segment);
    }
  }

  private String segment(String text) {
    String separator = ENGLISH.get("log.separator");
    if (!text.contains(separator)) return phrase(text);
    String[] parts = text.split(Pattern.quote(separator), -1);
    boolean translated = false;
    for (int i = 0; i < parts.length; i++) {
      String part = phrase(parts[i]);
      translated |= !part.equals(parts[i]);
      parts[i] = part;
    }
    return translated || text.equals(separator) ? String.join(strings.get("log.separator"), parts) : text;
  }

  private String phrase(String text) {
    String colon = ENGLISH.get("log.colon");
    int end = text.indexOf(colon);
    if (end >= 0) {
      String key = labels.get(text.substring(0, end));
      if (key != null) return key + strings.get("log.colon") + label(text.substring(end + colon.length()));
    }
    return label(text);
  }

  private String label(String text) {
    String fixed = labels.get(text);
    if (fixed != null) return fixed;
    for (Map.Entry<Pattern, String> entry : formats.entrySet()) {
      Matcher match = entry.getKey().matcher(text);
      if (match.matches()) return entry.getValue().replace("{0}", match.group(1));
    }
    Matcher node = NODE.matcher(text);
    String position = labels.get(ENGLISH.get("map.position"));
    if (position != null && node.matches()) {
      String room = labels.getOrDefault(node.group(1), node.group(1));
      return position.replace("{room}", room).replace("{n}", node.group(2));
    }
    return text;
  }
}
